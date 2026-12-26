"""The dashboard's What waits page of a route: what of it waits for a person, tried before it is saved (dashboard-pages, #188).

It reads through `fcon_server.delivery.browsing` and `fcon_server.delivery.trying`, and changes
through the settings service, as `fcon settings` does: each decides who may, and a change takes the
reason typed and is audited, refused or not. Trying a value only asks for the page with it in the
address, so nothing is written. A change that works is answered with a redirect (303) back to the
page; a refused one with the page and the refusal's text: 409 when someone else changed the value
since it was read, 400 for a value, a rule's name or a reason, 403 for a role that may not, 404 for a
route the code does not declare and for a setting that is not one of its approval.
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import Response
from starlette.exceptions import HTTPException

from fcon_sdk.core.gate_policy import RULE, WHAT_A_RULE_NAME_IS, is_rule_name
from fcon_server import waits_views as views
from fcon_server.catalog.known_settings import Kind, SettingRefusedError
from fcon_server.delivery import browsing, trying
from fcon_server.delivery.trying import Typed
from fcon_server.pages import render
from fcon_server.route_views import what_waits_path
from fcon_server.run_pages import as_sentence, caller_of, only_plain_names, store_of, who_of
from fcon_server.run_views import ROUTES_PATH, address
from fcon_server.setting_forms import Pressed, answer_change, shown, write_setting
from fcon_server.setting_views import CHANGED_FIELD, CLEAR_CHANGE, EDIT_FIELD, Asked

WAITS_PATH = ROUTES_PATH + "/{name}/what-waits"


def _waits_page(
    request: Request, name: str, asked: Asked, alert: str | None = None, status_code: int = 200
) -> Response:
    """What waits on the route, the form open as `asked`, the value typed in it tried, with a refusal's text if any."""
    store, caller = store_of(request), caller_of(request)
    route = browsing.show_route(store, caller, name)
    typed = None if asked.typed is None or not views.is_tried(asked.edit) else Typed(asked.edit, asked.typed)
    try:
        week = trying.last_week(store, caller, name, typed)
    except SettingRefusedError as refusal:
        week = trying.last_week(store, caller, name, None)
        alert, status_code = alert or as_sentence(SettingRefusedError(views.refused_text(refusal))), 400
    view = views.waits_view(who_of(request), route, week, asked, alert)
    return render("route_what_waits.html", view, status_code, request=request)


def _asked(request: Request) -> Asked:
    """How the address asks for the page: a rule named and its value, or a setting's form open, with a value to try."""
    query = request.query_params
    named, changed = query.get(views.RULE_FIELD), query.get(CHANGED_FIELD, "")
    if named is not None:
        return Asked(edit=RULE + named, changed=changed, typed=query.get(views.VALUE_FIELD, ""))
    edit = query.get(EDIT_FIELD, "")
    if not views.is_settable(edit):
        return Asked(changed=changed)
    return Asked(edit=edit, changed=changed, typed=query.get(views.VALUE_FIELD))


def _changed(request: Request, name: str, setting: str, pressed: Pressed) -> Response:
    """Changes one of the route's approval settings; answers a redirect to its page, or the page with the refusal."""
    if not views.is_settable(setting):
        raise HTTPException(404)

    def refused(text: str, status: int) -> Response:
        """The page as it is now, answering the refusal."""
        return _waits_page(request, name, Asked(), text, status)

    def reopened(text: str, status: int) -> Response:
        """The page with the setting's form open again and the value typed still in it."""
        asked = Asked(edit=setting, typed=pressed.value, version=pressed.version)
        return _waits_page(request, name, asked, text, status)

    def write() -> None:
        """Makes the change; a refused value is told of in this page's names."""
        try:
            write_setting(request, Kind.ROUTE, name, setting, pressed)
        except SettingRefusedError as refusal:
            raise SettingRefusedError(views.refused_text(refusal)) from refusal

    return answer_change(
        write,
        views.called(setting),
        address(what_waits_path(name), ((CHANGED_FIELD, setting),)),
        refused,
        refused if pressed.value is None else reopened,
    )


def router() -> APIRouter:
    """The routes of a route's What waits page and its forms."""
    routes = APIRouter(dependencies=[Depends(only_plain_names)])

    @routes.get(WAITS_PATH)
    def waits_page(request: Request, name: str) -> Response:
        """What waits on the route, and what a value typed would have held of its last 7 days."""
        named = request.query_params.get(views.RULE_FIELD)
        if named is not None and not is_rule_name(named):
            refusal = f"A rule's name is {WHAT_A_RULE_NAME_IS}."
            return shown(lambda: _waits_page(request, name, Asked(), refusal, 400))
        return shown(lambda: _waits_page(request, name, _asked(request)))

    @routes.post(WAITS_PATH + "/{setting}")
    def setting_form(  # noqa: PLR0913  # the address's two names and the form's four fields
        request: Request,
        name: str,
        setting: str,
        version: Annotated[int, Form()],
        change: Annotated[Literal["set", "clear"], Form()],
        value: Annotated[str, Form()] = "",
        reason: Annotated[str, Form()] = "",
    ) -> Response:
        """Sets the mode, the group, a limit or a rule to the value given, or clears the operator's value."""
        new = None if change == CLEAR_CHANGE else value
        return _changed(request, name, setting, Pressed(new, version, reason))

    return routes
