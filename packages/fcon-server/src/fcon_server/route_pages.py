"""The dashboard's Routes pages: the routes, and a route's deliveries, set-aside records and settings (dashboard-pages, #174).

The routes read through `fcon_server.delivery.browsing`, send again and dismiss through
`fcon_server.delivery.acting`, and pause, resume, switch and set through the settings service, as
the commands do. Each service decides who may, takes the reason typed and audits each change and
refusal; the view (`fcon_server.route_views`) is built and its template rendered here. A change
that works is answered with a redirect (303) back to the page it was made on; a refused one with
that page and the refusal's text: 409 when someone else changed the thing since it was read, or
for a record that is closed; 400 for a value or a reason; 403 for a role that may not; 404 for a
route the code does not declare, and for a setting not changed here.
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import Response
from starlette.exceptions import HTTPException

from fcon_server import route_views as views
from fcon_server.catalog.known_settings import NONE, Kind
from fcon_server.dashboard.paging import parse_key
from fcon_server.delivery import acting, browsing
from fcon_server.delivery.acting import SetAsideRead
from fcon_server.delivery.browsing import Narrowed
from fcon_server.flow_views import SWITCH
from fcon_server.pages import render
from fcon_server.run_pages import (
    act,
    caller_of,
    clock_of,
    environment_of,
    id_in,
    id_or_none,
    only_plain_names,
    plain,
    store_of,
    who_of,
)
from fcon_server.run_views import AFTER_FIELD, BEFORE_FIELD, ROUTES_PATH, STATE_FIELD, address
from fcon_server.setting_forms import Pressed, answer_change, shown, write_setting
from fcon_server.setting_views import CHANGED_FIELD, CLEAR_CHANGE, EDIT_FIELD, Asked, words_of
from fcon_server.users.rights import Caller

ROUTE_PATH = ROUTES_PATH + "/{name}"
SET_ASIDE_PATH = ROUTE_PATH + "/set-aside"
SETTINGS_PATH = ROUTE_PATH + "/settings"
_LONGEST_ERROR_ID = 16  # `ErrorGroup.id`'s length


def _one_of(text: str, allowed: tuple[str, ...]) -> str | None:
    """`text` when it is one of `allowed`, else None: an unknown choice narrows nothing."""
    return text if text in allowed else None


def _before(text: str) -> str:
    """The key an older page starts at, as its address carries it; "" for one that does not read back."""
    key = parse_key(text)
    return "" if key is None else key.text()


# -- the pages ---------------------------------------------------------------------------------


def _routes_page(request: Request) -> Response:
    """The page of the routes after the name the address gives."""
    after = plain(request.query_params.get(AFTER_FIELD, ""))
    page = browsing.routes_page(store_of(request), caller_of(request), after or None)
    return render("routes.html", views.routes_view(who_of(request), page, after), request=request)


def _route_page(
    request: Request, name: str, changed: str = "", alert: str | None = None, status_code: int = 200
) -> Response:
    """A route with its failures by error and a page of its deliveries, narrowed as the address asks."""
    store, caller, query = store_of(request), caller_of(request), request.query_params
    route = browsing.show_route(store, caller, name)
    error = plain(request.query_params.get(views.ERROR_FIELD, ""))[:_LONGEST_ERROR_ID]
    narrowed = Narrowed(_one_of(query.get(STATE_FIELD, ""), views.DELIVERY_STATES), error or None)
    before = _before(query.get(BEFORE_FIELD, ""))
    read = views.RouteDeliveries(
        page=browsing.route_deliveries(store, caller, name, narrowed, parse_key(before)),
        errors=browsing.route_errors(store, caller, name),
        narrowed=narrowed,
        before=before,
    )
    view = views.route_view(who_of(request), route, read, changed, alert)
    return render("route.html", view, status_code, request=request)


def _set_aside_page(
    request: Request, name: str, asked: views.SetAsideAsked, alert: str | None = None, status_code: int = 200
) -> Response:
    """A page of the route's set-aside records as `asked`, with a refusal's text if any."""
    store, caller = store_of(request), caller_of(request)
    route = browsing.show_route(store, caller, name)
    read = views.RouteSetAside(
        page=browsing.set_aside_page(store, caller, name, Narrowed(asked.state), parse_key(asked.before)),
        acted_on=None if asked.record is None else browsing.set_aside_key(store, caller, name, asked.record),
    )
    view = views.set_aside_view(who_of(request), route, read, asked, alert)
    return render("route_set_aside.html", view, status_code, request=request)


def _settings_page(
    request: Request, name: str, asked: Asked, alert: str | None = None, status_code: int = 200
) -> Response:
    """The route's settings as `asked`, with a refusal's text if any."""
    route = browsing.show_route(store_of(request), caller_of(request), name)
    view = views.route_settings_view(who_of(request), route, asked, alert)
    return render("route_settings.html", view, status_code, request=request)


def router() -> APIRouter:
    """The routes of the Routes pages that only show."""
    routes = APIRouter(dependencies=[Depends(only_plain_names)])

    @routes.get(ROUTES_PATH)
    def routes_page(request: Request) -> Response:
        """The routes in the code by name, with what is open on each and its last delivery."""
        return shown(lambda: _routes_page(request))

    @routes.get(ROUTE_PATH)
    def route_page(request: Request, name: str) -> Response:
        """A route: how it stands, its failures by error, and its deliveries."""
        return shown(lambda: _route_page(request, name, request.query_params.get(CHANGED_FIELD, "")))

    @routes.get(SET_ASIDE_PATH)
    def set_aside_page(request: Request, name: str) -> Response:
        """The route's set-aside records, newest first."""
        query = request.query_params
        asked = replace(
            _set_aside_asked(query.get(STATE_FIELD, ""), query.get(BEFORE_FIELD, "")),
            done=query.get(views.DONE_FIELD, ""),
            record=id_or_none(query.get(views.RECORD_FIELD, "")),
        )
        return shown(lambda: _set_aside_page(request, name, asked))

    @routes.get(SETTINGS_PATH)
    def settings_page(request: Request, name: str) -> Response:
        """The route's settings in force and their sources, with the form the address opens."""
        query = request.query_params
        asked = Asked(edit=query.get(EDIT_FIELD, ""), changed=query.get(CHANGED_FIELD, ""))
        return shown(lambda: _settings_page(request, name, asked))

    return routes


# -- the forms ---------------------------------------------------------------------------------


def _changed(request: Request, name: str, setting: str, pressed: Pressed, what: str) -> Response:
    """Sets one of the settings a route's own page changes; answers a redirect to it, or the page with the refusal."""

    def refused(text: str, status: int) -> Response:
        """The route's page as it is now, answering the refusal."""
        return _route_page(request, name, alert=text, status_code=status)

    done = address(views.route_path(name), ((CHANGED_FIELD, setting),))
    return answer_change(
        lambda: write_setting(request, Kind.ROUTE, name, setting, pressed), what, done, refused, refused
    )


def _until(request: Request, length: str) -> str:
    """The end of a pause of `length` from now, at the next whole minute, so a second press asks for the same end."""
    until = clock_of(request).now() + views.LENGTHS[length][1]
    whole = until.replace(second=0, microsecond=0)
    return (whole if whole == until else whole + timedelta(minutes=1)).isoformat(timespec="seconds")


def _setting_changed(request: Request, name: str, setting: str, pressed: Pressed) -> Response:
    """Changes one of the settings changed here; answers a redirect to the settings, or their page with the refusal."""
    if setting not in views.EDITABLE:
        raise HTTPException(404)

    def refused(text: str, status: int) -> Response:
        """The settings as they are now, answering the refusal."""
        return _settings_page(request, name, Asked(), text, status)

    def reopened(text: str, status: int) -> Response:
        """The settings with the form open again and the value typed still in it."""
        asked = Asked(edit=setting, typed=pressed.value, version=pressed.version)
        return _settings_page(request, name, asked, text, status)

    return answer_change(
        lambda: write_setting(request, Kind.ROUTE, name, setting, pressed),
        words_of(setting),
        address(views.settings_path(name), ((CHANGED_FIELD, setting),)),
        refused,
        refused if pressed.value is None else reopened,
    )


def _set_aside_asked(state: str, before: str, done: str = "") -> views.SetAsideAsked:
    """How the page of the set-aside records was asked for, an unknown state or place left out."""
    return views.SetAsideAsked(_one_of(state, views.SET_ASIDE_STATES), _before(before), done)


def _moved(
    request: Request, read: SetAsideRead, asked: views.SetAsideAsked, reason: str, move: Callable[[Caller], None]
) -> Response:
    """Makes a move of a set-aside record; answers a redirect to the page it was pressed on, or that page with the refusal."""

    def work(caller: Caller) -> str:
        """Makes the move and gives the page that shows it."""
        move(caller)
        done = ((views.DONE_FIELD, asked.done), (views.RECORD_FIELD, str(read.id)))
        return address(views.set_aside_path(read.route), (*asked.fields, *done))

    def refused(text: str, status: int) -> Response:
        """The page as it is now, answering the refusal."""
        return _set_aside_page(request, read.route, views.SetAsideAsked(asked.state, asked.before), text, status)

    return act(request, reason, work, refused, "record")


def actions_router() -> APIRouter:
    """The routes of the Routes pages' forms: pause, resume, switch, set, send again and dismiss."""
    routes = APIRouter(dependencies=[Depends(only_plain_names)])

    @routes.post(ROUTE_PATH + "/pause")
    def pause_form(
        request: Request,
        name: str,
        version: Annotated[int, Form()],
        length: Annotated[Literal["1h", "4h", "1d", "7d"], Form()],
        reason: Annotated[str, Form()] = "",
    ) -> Response:
        """Pauses the route for the length chosen."""
        return _changed(request, name, views.PAUSE, Pressed(_until(request, length), version, reason), "pause")

    @routes.post(ROUTE_PATH + "/resume")
    def resume_form(
        request: Request, name: str, version: Annotated[int, Form()], reason: Annotated[str, Form()] = ""
    ) -> Response:
        """Ends the route's pause, the code's too."""
        return _changed(request, name, views.PAUSE, Pressed(NONE, version, reason), "pause")

    @routes.post(ROUTE_PATH + "/switch")
    def switch_form(
        request: Request,
        name: str,
        version: Annotated[int, Form()],
        to: Annotated[Literal["on", "off"], Form()],
        reason: Annotated[str, Form()] = "",
    ) -> Response:
        """Switches the route on or off."""
        return _changed(request, name, SWITCH, Pressed(to, version, reason), "route")

    @routes.post(SETTINGS_PATH + "/{setting}")
    def setting_form(  # noqa: PLR0913  # the address's two names and the form's four fields
        request: Request,
        name: str,
        setting: str,
        version: Annotated[int, Form()],
        change: Annotated[Literal["set", "clear"], Form()],
        value: Annotated[str, Form()] = "",
        reason: Annotated[str, Form()] = "",
    ) -> Response:
        """Sets a setting to the value typed, or clears the operator's value."""
        new = None if change == CLEAR_CHANGE else value
        return _setting_changed(request, name, setting, Pressed(new, version, reason))

    @routes.post(SET_ASIDE_PATH + "/{record}/send-again")
    def send_again_form(  # noqa: PLR0913  # the address's two names and the form's four fields
        request: Request,
        name: str,
        record: str,
        version: Annotated[int, Form()],
        reason: Annotated[str, Form()] = "",
        state: Annotated[str, Form()] = "",
        before: Annotated[str, Form()] = "",
    ) -> Response:
        """Sends the set-aside record again at the version its page read."""
        read = SetAsideRead(name, id_in(record), version)
        store, environment = store_of(request), environment_of(request)
        asked = _set_aside_asked(state, before, views.SENT_AGAIN)
        return _moved(request, read, asked, reason, lambda caller: acting.send_again(store, caller, environment, read))

    @routes.post(SET_ASIDE_PATH + "/{record}/dismiss")
    def dismiss_form(  # noqa: PLR0913  # the address's two names and the form's four fields
        request: Request,
        name: str,
        record: str,
        version: Annotated[int, Form()],
        reason: Annotated[str, Form()] = "",
        state: Annotated[str, Form()] = "",
        before: Annotated[str, Form()] = "",
    ) -> Response:
        """Dismisses the set-aside record, for the reason typed, at the version its page read."""
        read = SetAsideRead(name, id_in(record), version)
        asked = _set_aside_asked(state, before, views.DISMISSED)
        return _moved(request, read, asked, reason, lambda caller: acting.dismiss(store_of(request), caller, read))

    return routes
