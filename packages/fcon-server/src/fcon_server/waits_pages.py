"""The dashboard's What waits page of a route: what of it waits for a person, ticked or made, tried before it is saved (dashboard-pages, #188; approval-ticks, #198).

It reads through `fcon_server.delivery.browsing` and `fcon_server.delivery.trying`, and changes
through the settings service, as `fcon settings` does: each decides who may, and a change takes the
reason typed and is audited, refused or not. Trying a value, or a rule the rule maker makes, only asks
for the page with it in the address, so nothing is written. Saving the boxes makes the fewest setting
changes (`fcon_server.waits_choices`), one after another, and stops at the first refused. A change
that works is answered with a redirect (303) back to the page; a refused one with the page and the
refusal's text: 409 when someone else changed the value since it was read, 400 for a value, a rule's
name, a condition or a reason, 403 for a role that may not, 404 for a route the code does not declare
and for a setting that is not one of its approval.
"""

from collections.abc import Mapping
from dataclasses import replace
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from starlette.datastructures import QueryParams
from starlette.exceptions import HTTPException

from fcon_sdk.core.gate import RuleError, Scope
from fcon_sdk.core.gate_policy import MODE, RULE, WHAT_A_RULE_NAME_IS, is_rule_name
from fcon_server import waits_views as views
from fcon_server.catalog.known_settings import Kind, SettingRefusedError
from fcon_server.delivery import browsing, trying
from fcon_server.delivery.trying import Typed
from fcon_server.pages import render
from fcon_server.route_views import what_waits_path
from fcon_server.rule_maker import SCOPES, Made, MakerError, NotANumberError, rule_line, rule_name
from fcon_server.rule_maker_views import COLUMN_FIELD, CONDITION_FIELD, RULE_FIELD, VALUE_FIELD, WAITS_FIELD
from fcon_server.run_pages import as_sentence, caller_of, form_fields, only_plain_names, store_of, who_of
from fcon_server.run_views import ROUTES_PATH, address
from fcon_server.setting_forms import Pressed, answer_change, shown, write_setting
from fcon_server.setting_views import CHANGED_FIELD, CLEAR_CHANGE, EDIT_FIELD, Asked
from fcon_server.waits_box_views import NO_APPROVAL, SCOPE_PREFIX, TICK_PREFIX, VERSION_PREFIX
from fcon_server.waits_choices import boxes, changes_of
from fcon_server.waits_views import Making

WAITS_PATH = ROUTES_PATH + "/{name}/what-waits"


def _waits_page(  # noqa: PLR0913  # the route, how the page was asked for, and a refusal's text and status
    request: Request,
    name: str,
    asked: Asked,
    alert: str | None = None,
    status_code: int = 200,
    making: Making | None = None,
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
    view = views.waits_view(who_of(request), route, week, asked, alert, making or Making())
    return render("route_what_waits.html", view, status_code, request=request)


def _asked(query: QueryParams) -> Asked:
    """How the address asks for the page: the form of the mode, the group or a limit open, with a value to try."""
    edit, changed = query.get(EDIT_FIELD, ""), query.get(CHANGED_FIELD, "")
    if not views.is_settable(edit) or edit.startswith(RULE):  # a rule is changed with the rule maker
        return Asked(changed=changed)
    return Asked(edit=edit, changed=changed, typed=query.get(VALUE_FIELD))


def _tried_rule(request: Request, name: str, making: Making, made: Made) -> Response:
    """The page with the rule the maker's choices make tried, named after them unless it is a rule changed; 400 for no such rule."""
    try:
        line = rule_line(made)
    except NotANumberError as refusal:
        return _waits_page(request, name, Asked(), None, 400, replace(making, value_problem=str(refusal)))
    except (MakerError, RuleError) as refusal:
        return _waits_page(request, name, Asked(), as_sentence(refusal), 400, making)
    route = browsing.show_route(store_of(request), caller_of(request), name)
    taken = {each.setting.removeprefix(RULE) for each in route.entry.settings if each.setting.startswith(RULE)}
    rule = making.fixed or rule_name(made.column, made.condition, taken)
    return _waits_page(request, name, Asked(edit=RULE + rule, typed=line), making=making)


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


def _ticked(form: Mapping[str, str]) -> dict[str, Scope]:
    """The boxes ticked, by their keys, each with how much waits; 400 for a scope not in the list."""
    scopes = {key for key, _ in SCOPES}
    ticked = {
        key.removeprefix(TICK_PREFIX): form.get(SCOPE_PREFIX + key.removeprefix(TICK_PREFIX), "change")
        for key in form
        if key.startswith(TICK_PREFIX)
    }
    if not set(ticked.values()) <= scopes:
        raise HTTPException(400)
    return {key: cast(Scope, scope) for key, scope in ticked.items()}


def _versions(form: Mapping[str, str]) -> dict[str, int]:
    """The version the page read of each setting it names; 400 for one that is no number."""
    read = {key.removeprefix(VERSION_PREFIX): value for key, value in form.items() if key.startswith(VERSION_PREFIX)}
    if not all(value.isascii() and value.isdigit() and len(value) < 10 for value in read.values()):
        raise HTTPException(400)
    return {setting: int(value) for setting, value in read.items()}


def _chosen(request: Request, name: str, form: Mapping[str, str]) -> Response:
    """Saves the boxes as ticked: each setting change in turn at the version the page read, stopping at the first refused.

    Boxes sent as they are change nothing, and the page is answered with no notice.
    """
    ticked, versions, reason = _ticked(form), _versions(form), form.get("reason", "")

    def refused(text: str, status: int) -> Response:
        """The page as it is now, answering the refusal."""
        return _waits_page(request, name, Asked(), text, status)

    def chosen() -> Response:
        """The changes the boxes make, made; or back to the page when there are none."""
        route = browsing.show_route(store_of(request), caller_of(request), name)
        only_required = route.setting(MODE).value == NO_APPROVAL
        changes = changes_of(boxes(route.entry.settings), ticked, only_required=only_required)
        if not changes:
            return RedirectResponse(what_waits_path(name), status_code=303)

        def write() -> None:
            """Makes each change in turn; a refusal stops the rest, and answer_change tells of it."""
            for setting, value in changes:
                write_setting(request, Kind.ROUTE, name, setting, Pressed(value, versions.get(setting, 0), reason))

        done = address(what_waits_path(name), ((CHANGED_FIELD, views.CHOICES_CHANGED),))
        return answer_change(write, "choices of what needs approval", done, refused, refused)

    return shown(chosen)


def router() -> APIRouter:
    """The routes of a route's What waits page and its forms."""
    routes = APIRouter(dependencies=[Depends(only_plain_names)])

    @routes.get(WAITS_PATH)
    def waits_page(request: Request, name: str) -> Response:
        """What waits on the route, and what a value typed, or a rule made, would have held of its last 7 days."""
        query = request.query_params
        fixed = query.get(RULE_FIELD)
        if fixed is not None and not is_rule_name(fixed):
            refusal = f"A rule's name is {WHAT_A_RULE_NAME_IS}."
            return shown(lambda: _waits_page(request, name, Asked(), refusal, 400))
        if CONDITION_FIELD in query:
            values = (query.get(field, "") for field in (COLUMN_FIELD, CONDITION_FIELD, VALUE_FIELD))
            made = Made(*values, scope=query.get(WAITS_FIELD, "change"))
            return shown(lambda: _tried_rule(request, name, Making(made, fixed), made))
        return shown(lambda: _waits_page(request, name, _asked(query), making=Making(fixed=fixed)))

    @routes.post(WAITS_PATH)
    def choices_form(request: Request, name: str, form: Annotated[dict[str, str], Depends(form_fields)]) -> Response:
        """Saves the boxes of what needs approval as ticked."""
        return _chosen(request, name, form)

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
