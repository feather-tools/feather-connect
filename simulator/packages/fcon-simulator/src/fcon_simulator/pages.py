"""The control page (design decision 4): every running system side by side, a card each, and its forms.

`GET /` renders the page from the views (views.py), each card on the tab the address selects
(`/?erp-1=prices&pos-1=flaky`, tabs.py). `/fragments/<system>/<tab>` is the part of a tab that
refreshes itself (HTMX): a table of entries, the calls answered or the events sent. The forms post
to `/control/<system>/...` with the page's query, call the control service the API calls too, and
answer 303 to the page with the same tabs (built from known names only), or the page again with
status 400 and the problem beside the form. Works with scripts off.
"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.datastructures import FormData

from fcon_simulator.control import Control
from fcon_simulator.entries import NotFound, Refusal
from fcon_simulator.state import SystemState
from fcon_simulator.tables import Editing, Problem
from fcon_simulator.tabs import Selection, first_tab, page_address, selection, tab_names
from fcon_simulator.views import LIVE_KINDS, SYSTEM_FORM, Shown, SystemView, selected_tab, system_view

TEMPLATES = Jinja2Templates(directory=Path(__file__).parent / "templates")
TITLE = "Feather Connect simulator"
TRUE_OR_FALSE = {"true": True, "false": False}  # how a form says on or off

type Action = Callable[[FormData], object]


@dataclass(frozen=True)
class Place:
    """Which system and which form a request comes from, for where a problem with it is shown."""

    system: str
    form: str  # as tables.Problem names forms


def _selected(request: Request, control: Control) -> Selection:
    """The tabs the request's address selects: only running systems' names and their own tabs."""
    return selection(dict(request.query_params), (state.system for state in control.systems()))


def _views(request: Request, control: Control, editing: Editing | None, problem: Problem | None) -> list[SystemView]:
    """Every system's card: on the tab the address selects, or the one its edited row or refused form is on.

    Each card's links keep the tab every card shows, so a link or a form's answer shows them again.
    """
    asked = Shown(_selected(request, control), editing, problem)
    states = control.systems()
    tabs = {state.system.name: selected_tab(state, asked) for state in states}
    shown = Shown(_beyond_first(states, tabs), editing, problem)
    return [system_view(state, str(request.base_url), tabs[state.system.name], shown) for state in states]


def _beyond_first(states: list[SystemState], tabs: Selection) -> Selection:
    """The tabs shown that an address must name: those that are not their card's first."""
    return {
        state.system.name: tabs[state.system.name]
        for state in states
        if tabs[state.system.name] != first_tab(state.system)
    }


def _page(request: Request, control: Control, editing: Editing | None, problem: Problem | None = None) -> Response:
    """The control page, a row open when `editing` names one; status 400 with `problem` shown."""
    views = _views(request, control, editing, problem)
    return TEMPLATES.TemplateResponse(
        request, "control.html", {"title": TITLE, "systems": views}, status_code=200 if problem is None else 400
    )


async def _act(request: Request, control: Control, place: Place, action: Action) -> Response:
    """Do what the form at `place` asks; 303 to the page with the same tabs, or the page again with the problem.

    A refused edit keeps its row open, with what was typed.
    """
    form = await request.form()
    try:
        action(form)
    except Refusal as refusal:
        refused = Problem(place.system, place.form, str(refusal), _text_values(form), refusal.field)
        return _page(request, control, _editing_of(refused), refused)
    return RedirectResponse(page_address(_selected(request, control)), status_code=303)


def _editing_of(problem: Problem) -> Editing | None:
    """The row to keep open for a refused edit."""
    kind_and_key = problem.form.removeprefix("edit:")
    if kind_and_key == problem.form:
        return None
    kind, key = kind_and_key.split(":", 1)
    return Editing(problem.system, kind, key)


def _text_values(form: FormData) -> dict[str, str]:
    """A form's text fields by name."""
    return {name: value for name, value in form.items() if isinstance(value, str)}


def _switch_values(form: FormData) -> dict[str, object]:
    """A form's text fields by name, its `on` ("true" or "false") as a truth value; anything else as typed."""
    values: dict[str, object] = dict(_text_values(form))
    if "on" in values:
        values["on"] = TRUE_OR_FALSE.get(str(values["on"]), values["on"])
    return values


def routes(control: Control) -> APIRouter:
    """The control page's routes, on the control service `control`."""
    router = APIRouter()

    @router.get("/", response_class=HTMLResponse)
    async def control_page(request: Request, edit: str | None = None) -> Response:
        """The control page; `?<system>=<tab>` selects a card's tab, `?edit=<system>.<kind>.<key>` opens that row."""
        return _page(request, control, Editing.parse(edit), None)

    @router.get("/fragments/{name}/{tab}", response_class=HTMLResponse)
    async def live_part(request: Request, name: str, tab: str) -> Response:
        """The part of a card's tab that refreshes itself, as it is now; 404 for a tab that does not."""
        state = control.state(name)
        if tab not in tab_names(state.system):
            raise NotFound(f"{state.system.title} has no tab {tab!r}.")
        view = system_view(state, str(request.base_url), tab, Shown(_selected(request, control)))
        if view.content.kind not in LIVE_KINDS:
            raise NotFound(f"{state.system.title}'s tab {tab!r} does not refresh itself.")
        return TEMPLATES.TemplateResponse(request, "_live.html", {"system": view})

    _system_forms(router, control)
    _flaky_forms(router, control)
    _entry_forms(router, control)
    return router


def _system_forms(router: APIRouter, control: Control) -> None:
    """The routes of the forms that switch the mode, set automatic mode's mix and reset a system."""

    @router.post("/control/{name}/mode")
    async def switch_mode(request: Request, name: str) -> Response:
        """Switch the system's mode, its mix kept (the mode switch)."""
        control.state(name)
        return await _act(
            request, control, Place(name, "mode"), lambda form: control.set_mode(name, _text_values(form))
        )

    @router.post("/control/{name}/mix")
    async def set_mix(request: Request, name: str) -> Response:
        """Set automatic mode's mix, staying in automatic mode."""
        control.state(name)
        return await _act(
            request,
            control,
            Place(name, "mix"),
            lambda form: control.set_mode(name, {**_text_values(form), "mode": "automatic"}),
        )

    @router.post("/control/{name}/reset")
    async def reset(request: Request, name: str) -> Response:
        """Reset the system to its starting set."""
        control.state(name)
        return await _act(request, control, Place(name, SYSTEM_FORM), lambda form: control.reset(name, {}))


def _flaky_forms(router: APIRouter, control: Control) -> None:
    """The routes of the Flaky tab's forms: the flaky calls switch, All on, All off, Share for all, and Save."""

    @router.post("/control/{name}/flaky")
    async def switch_flaky(request: Request, name: str) -> Response:
        """Switch the system's flaky calls on or off."""
        control.state(name)
        return await _act(
            request, control, Place(name, "flaky"), lambda form: control.set_flaky(name, _switch_values(form))
        )

    @router.post("/control/{name}/scenarios/every")
    async def set_every(request: Request, name: str) -> Response:
        """Switch every failure scenario on or off (All on, All off), or give each the same share (Share for all)."""
        control.state(name)
        return await _act(
            request,
            control,
            Place(name, "flaky"),
            lambda form: control.set_every_scenario(name, _switch_values(form)),
        )

    @router.post("/control/{name}/scenarios")
    async def set_scenarios(request: Request, name: str) -> Response:
        """Switch each failure scenario on or off, for its share."""
        state = control.state(name)

        def set_each(form: FormData) -> None:
            """Set every scenario of the system from the form, or none when one setting is refused."""
            switched_on = form.getlist("on")
            control.set_scenarios(
                name,
                {
                    scenario.name: {
                        "on": scenario.name in switched_on,
                        "share": form.get(f"share-{scenario.name}", str(state.setting(scenario.name).share)),
                    }
                    for scenario in state.scenarios
                },
            )

        return await _act(request, control, Place(name, "scenarios"), set_each)


def _entry_forms(router: APIRouter, control: Control) -> None:
    """The routes of the forms that add, change and delete an entry.

    An entry's key is the rest of the path, so a key may hold a slash; a delete has an address of
    its own, so no key can be taken for an action.
    """

    @router.post("/control/{name}/entries/{kind}")
    async def add_entry(request: Request, name: str, kind: str) -> Response:
        """Add an entry."""
        control.state(name)
        return await _act(
            request, control, Place(name, f"add:{kind}"), lambda form: control.add_entry(name, kind, _text_values(form))
        )

    @router.post("/control/{name}/entries/{kind}/{key:path}")
    async def save_entry(request: Request, name: str, kind: str, key: str) -> Response:
        """Save the entry's row edited in place."""
        control.state(name)
        return await _act(
            request,
            control,
            Place(name, f"edit:{kind}:{key}"),
            lambda form: control.change_entry(name, kind, key, _text_values(form)),
        )

    @router.post("/control/{name}/delete/{kind}/{key:path}")
    async def delete_entry(request: Request, name: str, kind: str, key: str) -> Response:
        """Delete an entry."""
        control.state(name)
        return await _act(
            request, control, Place(name, SYSTEM_FORM), lambda form: control.delete_entry(name, kind, key)
        )
