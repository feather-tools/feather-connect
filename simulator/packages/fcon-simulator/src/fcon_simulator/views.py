"""What the control page shows of a system, computed in Python so the templates only print it.

`system_view` turns a system's state into a `SystemView`: its card's head (title, mode and flaky
pills, address), its controls (the mode switch, automatic mode's mix, reset), its tabs (tabs.py)
and what the tab shown holds (`TabContent`): a table of a kind of entry with the add form under a
kind it serves (tables.py), the calls it answered, the events it sent, its failure scenarios
(views_flaky.py) or the calls a program can make (api_docs.py). A refused form's problem is shown
beside it, and its card shows the tab the form is on (`selected_tab`; design decision 4).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

from fcon_simulator.api_docs import ApiCall, api_calls, short_path
from fcon_simulator.state import SystemState
from fcon_simulator.tables import (
    CALLS_COLUMNS,
    AddForm,
    CallRow,
    Editing,
    EventRow,
    Input,
    Problem,
    Table,
    add_form,
    call_rows,
    event_rows,
    received_table,
    served_table,
)
from fcon_simulator.tabs import API, FLAKY, RECEIVED, SENT, Selection, first_tab, query_text, tab_label, tab_names
from fcon_simulator.views_flaky import FlakyView, flaky_view, in_effect_count

SYSTEM_FORM = "system"  # a problem with no form of its own (a delete, a reset): shown under the title
MODE_FORMS = ("mode", "mix")  # the mode switch and the mix form share one alert
LIVE_KINDS = (
    "entries",
    "calls",
    "events",
)  # tabs that refresh themselves; the Flaky and API tabs hold forms or stay put


@dataclass(frozen=True)
class TabLink:
    """A tab of a card: what it reads, the count beside it ("" for none), where it leads, whether it is shown.

    `warn` marks a count that is a warning (failure scenarios in effect).
    """

    label: str
    count: str
    href: str
    current: bool
    warn: bool = False


@dataclass(frozen=True)
class Pill:
    """A short state shown beside a system's title and in the summary strip: its text and its tone."""

    text: str
    tone: str  # "manual", "automatic", "flaky" or "calm": a colour of the stylesheet


@dataclass(frozen=True)
class ApiTab:
    """The API tab: the calls the system describes, and where its OpenAPI document is downloaded ("" if none)."""

    calls: tuple[ApiCall, ...]
    download: str
    file_name: str


@dataclass(frozen=True)
class TabContent:
    """What the tab shown holds; only the parts of its kind are set.

    - a kind of entry: `table`, and `add_form` under a kind the system serves;
    - Received: `calls`, a column per header in `call_headers`;
    - Sent: `events`, and the hub's address (or why there is none);
    - Flaky: `flaky`; API: `api`.
    """

    kind: str  # "entries", "calls", "events", "flaky" or "api"
    table: Table | None = None
    add_form: AddForm | None = None
    calls: tuple[CallRow, ...] = ()
    call_headers: tuple[str, ...] = ()
    calls_columns: int = CALLS_COLUMNS
    events: tuple[EventRow, ...] = ()
    flaky: FlakyView | None = None
    api: ApiTab | None = None


@dataclass(frozen=True)
class SystemView:
    """Everything the control page shows of one system: its card's head and controls, its tabs, the tab shown.

    `query` is the page's query ("?..." or ""), added to every form's address so its answer shows
    the same tabs. `live` says whether the tab shown refreshes itself (`fragment` is where from).
    """

    name: str
    title: str
    address_url: str
    automatic: bool
    switch_to: str  # the mode the mode switch puts the system in: the other one
    mode_pill: Pill
    flaky_pill: Pill
    summary: str  # its chip in the summary strip, after its title: "Manual · Flaky off"
    mix: tuple[Input, ...]
    mode_problem: str | None
    mode_problem_id: str
    problem: str | None  # a problem with no form of its own
    query: str
    tabs: tuple[TabLink, ...]
    tab: str
    content: TabContent
    live: bool
    fragment: str
    sends_events: bool
    hub_address: str


@dataclass(frozen=True)
class Shown:
    """What the page shows around one card: its tabs `selected`, the row being edited, a form's problem."""

    selected: Selection
    editing: Editing | None = None
    problem: Problem | None = None


def system_view(state: SystemState, base_url: str, tab: str, shown: Shown) -> SystemView:
    """The view of one system's card on the page served at `base_url`, showing its tab `tab`."""
    name = state.system.name
    problem = shown.problem if shown.problem is not None and shown.problem.system == name else None
    editing = shown.editing if shown.editing is not None and shown.editing.system == name else None
    query = query_text(shown.selected)
    content = _content(state, tab, Shown(shown.selected, editing, problem))
    return SystemView(
        name=name,
        title=state.system.title,
        address_url=f"{base_url.rstrip('/')}/systems/{name}/",
        automatic=state.mode == "automatic",
        switch_to="manual" if state.mode == "automatic" else "automatic",
        mode_pill=mode_pill(state),
        flaky_pill=flaky_pill(state),
        summary=_summary(state),
        mix=_mix_inputs(state, problem),
        mode_problem=problem.message if problem is not None and problem.form in MODE_FORMS else None,
        mode_problem_id=f"{name}-mode-problem",
        problem=problem.message if problem is not None and problem.form == SYSTEM_FORM else None,
        query=query,
        tabs=tuple(_tab_link(state, one, tab, shown.selected) for one in tab_names(state.system)),
        tab=tab,
        content=content,
        live=editing is None and content.kind in LIVE_KINDS,
        fragment=f"/fragments/{name}/{tab}{query}",
        sends_events=state.system.sends_events,
        hub_address=_shown_address(state.system.hub_address),
    )


def _content(state: SystemState, tab: str, shown: Shown) -> TabContent:
    """What the tab `tab` of the system's card holds."""
    query = query_text(shown.selected)
    for kind in state.system.serves:
        if kind.name == tab:
            table = served_table(state, kind, shown.selected, shown.editing, shown.problem)
            return TabContent("entries", table, add_form(state.system.name, kind, query, shown.problem))
    for kind in state.system.receives:
        if kind.name == tab:
            return TabContent("entries", received_table(state, kind))
    if tab == RECEIVED:
        headers = state.system.call_headers
        rows = call_rows(state, short_path)
        return TabContent("calls", calls=rows, call_headers=headers, calls_columns=CALLS_COLUMNS + len(headers))
    if tab == SENT:
        return TabContent("events", events=event_rows(state))
    if tab == FLAKY:
        return TabContent("flaky", flaky=flaky_view(state, query, shown.problem))
    return TabContent("api", api=_api_tab(state))


def _tab_link(state: SystemState, tab: str, shown: str, selected: Selection) -> TabLink:
    """The link of one tab of the system's card, with its count; the other cards' tabs kept as they are."""
    name = state.system.name
    others = {system: one for system, one in selected.items() if system != name}
    linked = others if tab == first_tab(state.system) else {**others, name: tab}
    count, warn = _count(state, tab)
    return TabLink(tab_label(state.system, tab), count, "/" + query_text(linked), tab == shown, warn)


def _count(state: SystemState, tab: str) -> tuple[str, bool]:
    """The count a tab shows beside its label ("" for none), and whether it is a warning."""
    if tab in (kind.name for kind in state.system.serves):
        return str(len(state.entries(tab))), False
    if tab in (kind.name for kind in state.system.receives):
        return str(len(state.received(tab))), False
    if tab == FLAKY:
        on = in_effect_count(state)
        return str(on), on > 0
    counts: Mapping[str, int] = {RECEIVED: len(state.calls()), SENT: len(state.events())}
    return (str(counts[tab]), False) if tab in counts else ("", False)


def mode_pill(state: SystemState) -> Pill:
    """The system's mode, as its pill reads: Manual or Automatic."""
    return Pill("Automatic", "automatic") if state.mode == "automatic" else Pill("Manual", "manual")


def flaky_pill(state: SystemState) -> Pill:
    """Whether the system fails on purpose, as its pill reads: "Flaky: off", or how many scenarios are in effect."""
    on = in_effect_count(state)
    return Pill(f"Flaky: {on} on", "flaky") if on else Pill("Flaky: off", "calm")


def _summary(state: SystemState) -> str:
    """The system's chip in the summary strip, after its title: its mode, and whether it fails on purpose."""
    on = in_effect_count(state)
    return f"{mode_pill(state).text} · Flaky {f'{on} on' if on else 'off'}"


def _api_tab(state: SystemState) -> ApiTab:
    """The API tab: the calls the system's OpenAPI document lists, each path shortened, and its download address."""
    description = state.system.api_description
    if description is None:
        return ApiTab((), "", "")
    name = state.system.name
    calls = tuple(ApiCall(one.method, short_path(one.path), one.summary) for one in api_calls(description))
    return ApiTab(calls, f"/api/systems/{name}/openapi.json", f"{name}-openapi.json")


def _shown_address(address: str | None) -> str:
    """The hub's address as the Sent tab shows it: without a user name, password or query, which may hold a secret."""
    if address is None:
        return ""
    parts = urlsplit(address)
    port = f":{parts.port}" if parts.port is not None else ""
    return f"{parts.scheme}://{parts.hostname}{port}{parts.path}"


def _mix_inputs(state: SystemState, problem: Problem | None) -> tuple[Input, ...]:
    """The mix form's fields, for automatic mode: what was typed when it was refused, else what is set."""
    name = state.system.name
    refused = problem if problem is not None and problem.form == "mix" else None
    settings = (
        ("interval_seconds", "Every (seconds)", f"{state.mix.interval_seconds:g}", "decimal"),
        ("adds", "Adds", str(state.mix.adds), "numeric"),
        ("changes", "Changes", str(state.mix.changes), "numeric"),
        ("deletes", "Deletes", str(state.mix.deletes), "numeric"),
    )
    return tuple(
        Input(
            f"{name}-{field_name}",
            field_name,
            label,
            value if refused is None else refused.typed.get(field_name, value),
            f"{name}-mode-problem" if refused is not None and refused.field_name == field_name else None,
            inputmode,
        )
        for field_name, label, value, inputmode in settings
    )


def selected_tab(state: SystemState, shown: Shown) -> str:
    """The tab a system's card shows: the one its edited row or refused form is on, else the one selected, else its first.

    A row edited, or an add or edit refused, is on its kind's tab; a refused scenarios or flaky form
    is on the Flaky tab.
    """
    name = state.system.name
    tabs = tab_names(state.system)
    if shown.editing is not None and shown.editing.system == name and shown.editing.kind in tabs:
        return shown.editing.kind
    problem = shown.problem
    if problem is not None and problem.system == name:
        if problem.form in ("scenarios", "flaky"):
            return FLAKY
        kind = problem.form.split(":")[1] if problem.form.startswith(("add:", "edit:")) else ""
        if kind in tabs:
            return kind
    return shown.selected.get(name, first_tab(state.system))


__all__ = ["API", "Shown", "SystemView", "selected_tab", "system_view"]
