"""The dashboard's Flows pages: the flows, a flow, its switch, schedule and time zone (packages-flows-workers-pages).

The routes read through `fcon_server.catalog.flows` and change through the settings service
(`fcon_server.catalog.operator_settings`), as `fcon settings` does, which decides who may, takes
the reason typed and audits each change and refusal; build the view (`fcon_server.flow_views`)
and render its template. A change that works is answered with a redirect (303) back to the page it
was made on; a refused one with that page and the refusal's text: 409 when someone else changed
the value since it was read, and for a flow waiting for another that is off; 400 for a value or a
reason; 403 for a role that may not; 404 for a flow the code does not declare, and for a setting
not changed here.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse, Response
from starlette.exceptions import HTTPException

from fcon_server import flow_views as views
from fcon_server.catalog.flows import list_flows, show_flow
from fcon_server.catalog.known_settings import BadValueError, Kind
from fcon_server.catalog.operator_settings import (
    NeedsAReasonError,
    NoSuchEntryError,
    NotInCodeError,
    WaitsForAnOffFlowError,
    clear_setting,
    set_setting,
)
from fcon_server.pages import not_allowed_page, render
from fcon_server.run_pages import (
    CHANGED_SINCE_READ,
    as_sentence,
    caller_of,
    environment_of,
    store_of,
    who_of,
    with_reason,
)
from fcon_server.run_views import FLOWS_PATH, address
from fcon_server.store.errors import ChangedBySomeoneElseError, NotFoundError
from fcon_server.users.rights import NotAllowedError

FLOW_PATH = FLOWS_PATH + "/{name}"

type _Refused = Callable[[str, int], Response]


def _flows_page(request: Request, changed: str = "", alert: str | None = None, status_code: int = 200) -> Response:
    """The flows, with how the one just switched stands, or a refusal's text."""
    flows = list_flows(store_of(request), caller_of(request))
    return render("flows.html", views.flows_view(who_of(request), flows, changed, alert), status_code, request=request)


def _flow_page(
    request: Request, name: str, asked: views.Asked, alert: str | None = None, status_code: int = 200
) -> Response:
    """A flow's page as `asked`, with a refusal's text if any."""
    flow = show_flow(store_of(request), caller_of(request), name)
    return render("flow.html", views.flow_view(who_of(request), flow, asked, alert), status_code, request=request)


def _shown(work: Callable[[], Response]) -> Response:
    """The page `work` gives; 403 for a role that may not see it, 404 for a flow the code does not declare."""
    try:
        return work()
    except NotAllowedError:
        return not_allowed_page()
    except NotFoundError, NoSuchEntryError, NotInCodeError:
        raise HTTPException(404) from None


def _change(  # the change, what it is of, and the three pages that may answer it
    work: Callable[[], object], what: str, done: str, refused: _Refused, reopened: _Refused
) -> Response:
    """Runs one change of the flow's `what`; answers a redirect to `done`, or a page with the refusal's text.

    `refused(text, status)` is the page as it is now, `reopened` the one with the form open again,
    for a value or a reason to type once more.
    """

    def changed() -> Response:
        """The answer to the change, whatever came of it."""
        try:
            work()
        except ChangedBySomeoneElseError:
            return refused(CHANGED_SINCE_READ.format(what), 409)
        except WaitsForAnOffFlowError as refusal:
            return refused(as_sentence(refusal), 409)
        except BadValueError as refusal:
            return reopened(f"{as_sentence(refusal)} {refusal.expected}", 400)
        except NeedsAReasonError as refusal:
            return reopened(as_sentence(refusal), 400)
        return RedirectResponse(done, status_code=303)

    return _shown(changed)


@dataclass(frozen=True)
class _Pressed:
    """What a form sent: the setting's new value (None to clear the operator's), the version its page read, the reason."""

    value: str | None
    version: int
    reason: str


def _written(request: Request, name: str, setting: str, pressed: _Pressed) -> None:
    """Sets or clears the flow's setting as the caller, for the reason typed, at the version its page read."""
    store, caller = store_of(request), with_reason(caller_of(request), pressed.reason)
    protected = environment_of(request).protected
    if pressed.value is None:
        clear_setting(store, caller, name, setting, protected=protected, read_version=pressed.version, kind=Kind.FLOW)
    else:
        set_setting(
            store,
            caller,
            name,
            setting,
            pressed.value,
            protected=protected,
            read_version=pressed.version,
            kind=Kind.FLOW,
        )


def _switched(request: Request, name: str, pressed: _Pressed, *, in_list: bool) -> Response:
    """Switches the flow; answers a redirect to the page the switch was pressed on, or that page with the refusal."""

    def refused(text: str, status: int) -> Response:
        """The page the switch was pressed on, answering the refusal."""
        if in_list:
            return _flows_page(request, alert=text, status_code=status)
        return _flow_page(request, name, views.Asked(), text, status)

    page, changed = (FLOWS_PATH, name) if in_list else (views.flow_path(name), views.SWITCH)
    done = address(page, ((views.CHANGED_FIELD, changed),))
    return _change(lambda: _written(request, name, views.SWITCH, pressed), "flow", done, refused, refused)


def _setting_changed(request: Request, name: str, setting: str, pressed: _Pressed) -> Response:
    """Changes one of the settings changed here; answers a redirect to the flow's page, or the page with the refusal."""
    if setting not in views.EDITABLE:
        raise HTTPException(404)

    def refused(text: str, status: int) -> Response:
        """The flow's page as it is now, answering the refusal."""
        return _flow_page(request, name, views.Asked(), text, status)

    def reopened(text: str, status: int) -> Response:
        """The flow's page with the form open again and the value typed still in it."""
        asked = views.Asked(edit=setting, typed=pressed.value, version=pressed.version)
        return _flow_page(request, name, asked, text, status)

    done = address(views.flow_path(name), ((views.CHANGED_FIELD, setting),))
    return _change(
        lambda: _written(request, name, setting, pressed),
        views.words_of(setting),
        done,
        refused,
        refused if pressed.value is None else reopened,
    )


def router() -> APIRouter:
    """The routes of the Flows pages."""
    routes = APIRouter()

    @routes.get(FLOWS_PATH)
    def flows_page(request: Request) -> Response:
        """Every flow the code declares: its package, switch, schedule in force and last run."""
        return _shown(lambda: _flows_page(request, request.query_params.get(views.CHANGED_FIELD, "")))

    @routes.get(FLOW_PATH)
    def flow_page(request: Request, name: str) -> Response:
        """A flow: its switch, its settings in force and their sources, with the form the address opens."""
        query = request.query_params
        asked = views.Asked(edit=query.get(views.EDIT_FIELD, ""), changed=query.get(views.CHANGED_FIELD, ""))
        return _shown(lambda: _flow_page(request, name, asked))

    @routes.post(FLOW_PATH + "/switch")
    def switch_form(  # noqa: PLR0913  # the address's name and the form's four fields
        request: Request,
        name: str,
        version: Annotated[int, Form()],
        to: Annotated[Literal["on", "off"], Form()],
        seen_on: Annotated[str, Form()] = "",
        reason: Annotated[str, Form()] = "",
    ) -> Response:
        """Switches the flow on or off, from the list or from its page."""
        return _switched(request, name, _Pressed(to, version, reason), in_list=seen_on == views.THE_LIST)

    @routes.post(FLOW_PATH + "/settings/{setting}")
    def setting_form(  # noqa: PLR0913  # the address's two names and the form's four fields
        request: Request,
        name: str,
        setting: str,
        version: Annotated[int, Form()],
        change: Annotated[Literal["set", "clear"], Form()],
        value: Annotated[str, Form()] = "",
        reason: Annotated[str, Form()] = "",
    ) -> Response:
        """Sets the schedule or its time zone to the value typed, or clears the operator's value."""
        new = None if change == views.CLEAR_CHANGE else value
        return _setting_changed(request, name, setting, _Pressed(new, version, reason))

    return routes
