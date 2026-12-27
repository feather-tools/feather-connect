"""What the pages under Overview print: the flow picture, the record counts, readiness, the budgets and the search (dashboard-pages).

Each view function takes what a service read and gives a frozen dataclass of texts, places and
addresses, so the templates only print. A name leads to its page only for a role that may open it.
Numbers are grouped by thousands; times are in UTC.
"""

from collections.abc import Sequence
from dataclasses import astuple, dataclass
from datetime import timedelta
from urllib.parse import quote

from fcon_server.budgets.rules import SECONDS
from fcon_server.catalog.known_settings import Kind
from fcon_server.dashboard.attention import Attention
from fcon_server.dashboard.budgets import BudgetShown
from fcon_server.dashboard.counts import Counts, Period, Received, Sent
from fcon_server.dashboard.picture import BOX_HEIGHT, BOX_WIDTH, COLUMNS, FLOWS, ROUTES, Box, Line, Picture
from fcon_server.dashboard.search import CONNECTION, LONGEST_SEARCH, OPENED_BY, Found, FoundRecord
from fcon_server.events.periods import FlowPeriod, PeriodsPage
from fcon_server.run_views import (
    BEFORE_FIELD,
    BUDGETS_PATH,
    CONNECTIONS_PATH,
    COUNTS_PATH,
    DATA_PATH,
    FLOW_FIELD,
    FLOWS_PATH,
    HOLDS_PATH,
    OVERVIEW_PATH,
    OVERVIEW_TABS,
    PICTURE_PATH,
    READINESS_PATH,
    ROUTES_PATH,
    SEARCH_PATH,
    Choice,
    Link,
    LookLine,
    Shell,
    Tile,
    Who,
    address,
    run_path,
    shell,
    when,
)
from fcon_server.users.rights import Action

PERIOD_FIELD, DAY_FIELD, SEARCH_FIELD, KEY_FIELD = "period", "day", "q", "key"
_PATHS = {
    Kind.FLOW: FLOWS_PATH,
    Kind.DATASET: DATA_PATH,
    Kind.ROUTE: ROUTES_PATH,
    CONNECTION: CONNECTIONS_PATH,
}


def _place(who: Who, heading: str, path: str, fields: tuple[tuple[str, str], ...] = ()) -> Shell:
    """The shell of a page under Overview, with its tabs."""
    crumbs = (Link("Overview", OVERVIEW_PATH), Link(heading, path))
    return shell(
        who, current=OVERVIEW_PATH, heading=heading, path=path, crumbs=crumbs, fields=fields, tabs=OVERVIEW_TABS
    )


def _named(who: Who, kind: str, name: str) -> Link:
    """The name of a flow, dataset, route or connection; with its page's address for a role that may open it."""
    action = OPENED_BY.get(kind)
    if action is None or not who.may(action):
        return Link(name, "")
    return Link(name, f"{_PATHS[kind]}/{quote(name, safe='')}")


def _flow_choices(flows: Sequence[str], chosen: str | None) -> tuple[Choice, ...]:
    """The options of a page's list of flows, every flow first."""
    return (Choice("", "All flows", chosen is None), *(Choice(name, name, name == chosen) for name in flows))


def _undeclared(flow: str) -> str:
    """What a page narrowed to a flow says when the code declares none of that name."""
    return f"The code declares no flow {flow}."


def _number(count: int) -> str:
    """A number grouped by thousands, as `1,204`."""
    return f"{count:,}"


# -- the overview's own lines ------------------------------------------------------------------


def look_lines(who: Who, found: Attention) -> tuple[LookLine, ...]:
    """What needs a look, for the overview; each leads to its page when `who` may open it."""
    routes = ROUTES_PATH if who.may(Action.SEE_DELIVERIES) else ""
    holds = HOLDS_PATH if who.may_decide_holds and who.may(Action.DECIDE_HOLDS) else ""
    return (
        LookLine(Link("Deliveries failed", routes), found.failed),
        LookLine(Link("Records set aside, as they were read or sent", routes), found.set_aside),
        LookLine(Link("Holds waiting for a person", holds), found.held),
        LookLine(Link("Flows waiting for their data", READINESS_PATH), found.flows_waiting),
    )


def records_today(counted: Counts) -> tuple[Tile, ...]:
    """Today's records on the overview: received, applied, refused, waiting, and in failed deliveries."""
    received, sent = counted.received, counted.sent
    return (
        Tile("records-received", _number(received.new + received.changed + received.deleted), "records received"),
        Tile("records-applied", _number(sent.applied), "applied"),
        Tile("records-refused", _number(sent.refused), "refused"),
        Tile("records-waiting", _number(sent.waiting), "waiting to be sent"),
        Tile("records-failed", _number(sent.failed), "in failed deliveries"),
    )


# -- the flow picture --------------------------------------------------------------------------

LONGEST_LABEL = 23  # characters of a name that fit in a box


@dataclass(frozen=True)
class BoxView:
    """A box drawn: its whole name, the name and note cut to fit, its page's address or none, its style and place."""

    name: str
    label: str
    note: str
    href: str
    style: str
    x: int
    y: int


@dataclass(frozen=True)
class LineView:
    """A line drawn: its path, and whether a flow only waits for the data."""

    path: str
    is_wait: bool


@dataclass(frozen=True)
class TitleView:
    """A column's title and where it stands."""

    text: str
    x: int


@dataclass(frozen=True)
class TableRow:
    """A box as a row of the table under the picture: its column, its name with its page, and its note."""

    column: str
    link: Link
    note: str


@dataclass(frozen=True)
class DrawnPicture:
    """The picture to print: its boxes, lines and columns' titles, its size, and the same boxes as a table's rows."""

    boxes: tuple[BoxView, ...]
    lines: tuple[LineView, ...]
    titles: tuple[TitleView, ...]
    width: int
    height: int
    rows: tuple[TableRow, ...]
    box_width: int = BOX_WIDTH
    box_height: int = BOX_HEIGHT


@dataclass(frozen=True)
class PictureView:
    """The Flow picture page: the flow chosen, and the picture, or why there is none."""

    shell: Shell
    flows: tuple[Choice, ...]
    picture: DrawnPicture | None
    nothing: str


def _note(box: Box) -> str:
    """What stands under a box's name: a system's kind, or whether a flow or route is on and its open work."""
    if box.column not in (FLOWS, ROUTES):
        return box.kind
    state = "off" if not box.is_on else "on" if box.paused_until is None else "paused"
    work = (
        (box.work.failed, "failed"),
        (box.work.held, "held"),
        (box.work.set_aside, "set aside"),
        (box.work.waiting, "waiting"),
    )
    return ", ".join([state, *(f"{_number(count)} {what}" for count, what in work if count)])


LONGEST_NOTE = 28  # characters of a note that fit in a box
_MORE = "and more"


def _fitted(note: str) -> str:
    """A note as it fits in a box: whole parts, the last ones left out and said to be; the table under the picture has all."""
    if len(note) <= LONGEST_NOTE:
        return note
    parts = note.split(", ")
    while len(parts) > 1 and len(", ".join([*parts, _MORE])) > LONGEST_NOTE:
        parts.pop()
    return _cut(", ".join([*parts, _MORE]), LONGEST_NOTE)


def _style(box: Box) -> str:
    """The class a box is coloured by: off, failed, busy (paused, held or records set aside), or as every other."""
    if not box.is_on:
        return "is-off"
    if box.work.failed:
        return "is-failed"
    return "is-busy" if box.paused_until is not None or box.work.held or box.work.set_aside else "is-plain"


def _cut(text: str, longest: int) -> str:
    """The text, its middle left out when it is longer than fits: the end of a name tells routes apart."""
    if len(text) <= longest:
        return text
    kept = longest - 1
    return f"{text[: kept // 2]}…{text[-(kept - kept // 2) :]}"


def _box_view(who: Who, box: Box) -> BoxView:
    """A box for `who`."""
    note = _note(box)
    link = _named(who, box.kind, box.name)
    return BoxView(box.name, _cut(box.name, LONGEST_LABEL), _fitted(note), link.href, _style(box), box.x, box.y)


def _line_view(line: Line) -> LineView:
    """A line as a curve from box to box."""
    middle = (line.x1 + line.x2) // 2
    return LineView(f"M{line.x1} {line.y1} C{middle} {line.y1} {middle} {line.y2} {line.x2} {line.y2}", line.is_wait)


def drawn(who: Who, picture: Picture) -> DrawnPicture | None:
    """The picture for `who`, its boxes leading only to pages they may open; None for one with no box, or too many."""
    if not picture.boxes:
        return None
    step = (picture.width - BOX_WIDTH) // (len(COLUMNS) - 1)
    return DrawnPicture(
        boxes=tuple(_box_view(who, box) for box in picture.boxes),
        lines=tuple(_line_view(line) for line in picture.lines),
        titles=tuple(TitleView(text, column * step) for column, text in enumerate(COLUMNS)),
        width=picture.width,
        height=picture.height,
        rows=tuple(TableRow(COLUMNS[box.column], _named(who, box.kind, box.name), _note(box)) for box in picture.boxes),
    )


def picture_view(who: Who, picture: Picture, flow: str | None) -> PictureView:
    """The Flow picture page for `who`, of every flow or of the one chosen."""
    if picture.is_too_big:
        nothing = "There are too many boxes to draw at once. Choose a flow."
    elif flow is not None:
        nothing = _undeclared(flow)
    else:
        nothing = "No flow yet. Flows appear here once a package that declares one is switched on."
    return PictureView(
        shell=_place(who, "Flow picture", PICTURE_PATH, ((FLOW_FIELD, flow or ""),)),
        flows=_flow_choices(picture.flows, flow),
        picture=drawn(who, picture),
        nothing=nothing,
    )


# -- the record counts -------------------------------------------------------------------------


@dataclass(frozen=True)
class CountLine:
    """A row of a table of counts: what is counted, beside what, and its numbers in the columns' order."""

    name: Link
    beside: Link | None
    numbers: tuple[str, ...]


RECEIVED_COLUMNS = ("New", "Changed", "Deleted", "Unchanged", "Set aside at read")
SENT_COLUMNS = ("Applied", "Already current", "Refused", "Still set aside", "Waiting", "Failed")
FLOW_COLUMNS = ("New", "Changed", "Deleted", "Unchanged", "Applied", "Refused", "Still set aside", "Waiting", "Failed")


@dataclass(frozen=True)
class CountsView:
    """The Record counts page: the period and flow chosen, and the counts by flow, dataset and route, a total under each.

    `is_shared` says that flows read a dataset together, so their rows come to more than All; `no_day` that no
    day was chosen, `nothing` that the code declares no such flow, in the counts' place.
    """

    shell: Shell
    periods: tuple[Choice, ...]
    day: str
    flows: tuple[Choice, ...]
    span: str
    by_flow: tuple[CountLine, ...]
    by_dataset: tuple[CountLine, ...]
    by_route: tuple[CountLine, ...]
    is_shared: bool
    no_day: str | None
    nothing: str | None
    flow_columns: tuple[str, ...] = FLOW_COLUMNS
    received_columns: tuple[str, ...] = RECEIVED_COLUMNS
    sent_columns: tuple[str, ...] = SENT_COLUMNS


def _received(counted: Received) -> tuple[str, ...]:
    """The numbers of what was received, in `RECEIVED_COLUMNS`' order."""
    numbers = (counted.new, counted.changed, counted.deleted, counted.unchanged, counted.set_aside)
    return tuple(_number(each) for each in numbers)


def _sent(counted: Sent) -> tuple[str, ...]:
    """The numbers of what was sent, in `SENT_COLUMNS`' order."""
    numbers = (
        counted.applied,
        counted.already_current,
        counted.refused,
        counted.still_set_aside,
        counted.waiting,
        counted.failed,
    )
    return tuple(_number(each) for each in numbers)


def _whole(received: Received, sent: Sent) -> tuple[str, ...]:
    """The numbers of a flow, in `FLOW_COLUMNS`' order: what it received, then what its routes sent."""
    applied, _already_current, *rest = _sent(sent)
    return (*_received(received)[:4], applied, *rest)


def _total(numbers: tuple[str, ...], *, is_beside: bool) -> CountLine:
    """The row under the others, of them all."""
    return CountLine(Link("All", ""), Link("", "") if is_beside else None, numbers)


def _span(period: Period) -> str:
    """When the period starts and ends."""
    return f"{when(period.starts_at)} to {when(period.ends_at)}"


def _is_shared(counted: Counts) -> bool:
    """Whether the flows' records come to more than those of all: a dataset two of them read is in both rows."""
    of_flows = zip(*(astuple(each.received) for each in counted.flows), strict=True)
    return any(sum(counts) > whole for counts, whole in zip(of_flows, astuple(counted.received), strict=False))


def counts_view(who: Who, counted: Counts, flow: str | None) -> CountsView:
    """The Record counts page for `who`."""
    period = counted.period
    day = f"{period.starts_at:%Y-%m-%d}" if period.named == "day" else ""
    named = (("today", "today"), ("24h", "the last 24 hours"), ("day", "the day"))
    flows = [
        CountLine(_named(who, Kind.FLOW, each.flow), None, _whole(each.received, each.sent)) for each in counted.flows
    ]
    datasets = [
        CountLine(
            _named(who, Kind.DATASET, each.dataset) if each.is_in_code else Link(each.dataset, ""),
            None,
            _received(each.received),
        )
        for each in counted.datasets
    ]
    routes = [
        CountLine(_named(who, Kind.ROUTE, each.route), _named(who, Kind.DATASET, each.dataset), _sent(each.sent))
        for each in counted.routes
    ]
    return CountsView(
        shell=_place(
            who,
            "Record counts",
            COUNTS_PATH,
            ((PERIOD_FIELD, period.named), (DAY_FIELD, day), (FLOW_FIELD, flow or "")),
        ),
        periods=tuple(Choice(value, text, value == period.named) for value, text in named),
        day=day,
        flows=_flow_choices(counted.flow_names, flow),
        span=_span(period),
        by_flow=(*flows, _total(_whole(counted.received, counted.sent), is_beside=False)),
        by_dataset=(*datasets, _total(_received(counted.received), is_beside=False)),
        by_route=(*routes, _total(_sent(counted.sent), is_beside=True)),
        is_shared=_is_shared(counted),
        no_day="No day was chosen, so this is today." if period.lacks_day else None,
        nothing=None if flow is None or counted.flows else _undeclared(flow),
    )


# -- readiness ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class PeriodLine:
    """A period of a waiting flow: its start and split value, its state, what it waits for, and the run it started."""

    flow: Link
    starts_at: str
    split: str
    state: str
    style: str
    waiting_for: tuple[str, ...]
    is_closed: bool
    run: Link | None


@dataclass(frozen=True)
class ReadinessView:
    """The Readiness page: the flow chosen, a page of periods, and the links to older ones and back to the newest."""

    shell: Shell
    flows: tuple[Choice, ...]
    lines: tuple[PeriodLine, ...]
    older: Link | None
    newest: Link | None
    empty: str


_STATE_STYLES = {"waiting": "state-running", "ready": "state-running", "fired": "state-done", "warned": "level-warning"}


def _period_line(who: Who, period: FlowPeriod) -> PeriodLine:
    """A period's row for `who`."""
    run = None
    if period.run_id is not None and period.fired_at is not None:
        run = Link(when(period.fired_at), run_path(period.run_id))
    return PeriodLine(
        flow=_named(who, Kind.FLOW, period.flow),
        starts_at=when(period.starts_at),
        split=period.split_value,
        state=period.state if period.firing == 1 else f"{period.state}, run again for late data",
        style=_STATE_STYLES.get(period.state, ""),
        waiting_for=tuple(period.waiting_for),
        is_closed=period.is_closed,
        run=run,
    )


def readiness_view(who: Who, page: PeriodsPage, flow: str | None, before: str) -> ReadinessView:
    """The Readiness page for `who`, at the page that started `before` (empty for the newest)."""
    fields = ((FLOW_FIELD, flow or ""),)
    older = None
    if page.older is not None:
        older = Link("Older periods", address(READINESS_PATH, (*fields, (BEFORE_FIELD, page.older.text()))))
    empty = "No period to show."
    if flow is not None and flow not in page.flows:
        empty = f"No flow {flow} waits for its data."
    elif not page.flows:
        empty = "No flow waits for its data: each runs on its schedule or by hand."
    return ReadinessView(
        shell=_place(who, "Readiness", READINESS_PATH, (*fields, (BEFORE_FIELD, before))),
        flows=_flow_choices(page.flows, flow),
        lines=tuple(_period_line(who, each) for each in page.periods),
        older=older,
        newest=Link("Newest periods", address(READINESS_PATH, fields)) if before else None,
        empty=empty,
    )


# -- the budgets -------------------------------------------------------------------------------


@dataclass(frozen=True)
class WindowLine:
    """A window of a budget: the calls used of those allowed, and when they are free again; for one that limits nothing, only used."""

    used: str
    free_again: str


@dataclass(frozen=True)
class BudgetLine:
    """A budget: its limits in words, the share kept, its windows, its connections, who uses it, and the tasks waiting for it."""

    name: str
    limits: tuple[str, ...]
    reserved: str
    windows: tuple[WindowLine, ...]
    connections: tuple[Link, ...]
    users: tuple[Link, ...]
    tasks_waiting: int


@dataclass(frozen=True)
class BudgetsView:
    """The Budgets page: one line per budget."""

    shell: Shell
    lines: tuple[BudgetLine, ...]
    empty: str = "No budget yet. A budget appears here once a dataset or route names one."


_PER = {"second": "a second", "minute": "a minute", "hour": "an hour", "day": "a day"}


def _budget_line(who: Who, shown: BudgetShown) -> BudgetLine:
    """A budget's row for `who`."""
    budget = shown.budget
    allowed = {
        "second": budget.per_second,
        "minute": budget.per_minute,
        "hour": budget.per_hour,
        "day": budget.per_day,
    }
    windows: list[WindowLine] = []
    for window in budget.windows:
        limit = allowed[window.length]
        used = f"{_number(window.used)}{'' if limit is None else f' of {_number(limit)}'} this {window.length}"
        free = when(window.window_start + timedelta(seconds=SECONDS[window.length]))
        windows.append(WindowLine(used.replace("this day", "today"), free if limit is not None and window.used else ""))
    limits = tuple(f"{_number(limit)} {_PER[length]}" for length, limit in allowed.items() if limit is not None)
    return BudgetLine(
        name=budget.name,
        limits=limits or ("no limit",),
        reserved=f"{budget.reserved_percent}%",
        windows=tuple(windows),
        connections=tuple(_named(who, CONNECTION, each) for each in shown.connections),
        users=tuple(_named(who, each.kind, each.name) for each in shown.users),
        tasks_waiting=shown.tasks_waiting,
    )


def budgets_view(who: Who, budgets: Sequence[BudgetShown]) -> BudgetsView:
    """The Budgets page for `who`."""
    return BudgetsView(_place(who, "Budgets", BUDGETS_PATH), tuple(_budget_line(who, each) for each in budgets))


# -- the search --------------------------------------------------------------------------------


@dataclass(frozen=True)
class RecordLine:
    """A record found: its dataset, its key with its history's address, its slice, and whether it is still there."""

    dataset: Link
    record: Link
    slice: str
    state: str


@dataclass(frozen=True)
class NameLine:
    """A name found, with its page, and what it is the name of."""

    name: Link
    kind: str


@dataclass(frozen=True)
class SearchView:
    """The Search page: the words searched for, the records of exactly that key, and the names that hold them."""

    shell: Shell
    typed: str
    records: tuple[RecordLine, ...]
    names: tuple[NameLine, ...]
    nothing: str | None
    more: str | None
    longest: int = LONGEST_SEARCH


def record_path(dataset: str, key: str) -> str:
    """A record's history, on the Data pages."""
    return address(f"{DATA_PATH}/{quote(dataset, safe='')}/record", ((KEY_FIELD, key),))


def _record_state(found: FoundRecord) -> str:
    """Whether the record is still there, and the version that last changed it."""
    state = "present" if found.is_present else "deleted"
    return state if found.version is None else f"{state}, version {found.version}"


def search_view(who: Who, typed: str, found: Found) -> SearchView:
    """The Search page for `who`: what the words `typed` found."""
    records = tuple(
        RecordLine(
            _named(who, Kind.DATASET, each.dataset),
            Link(each.key, record_path(each.dataset, each.key)),
            each.slice,
            _record_state(each),
        )
        for each in found.records
    )
    nothing = None
    if not typed.strip():
        nothing = "Type part of a name, or a record's whole key."
    elif len(typed.strip()) > LONGEST_SEARCH:
        nothing = f"Search for {LONGEST_SEARCH} characters at most."
    elif not found.names and not found.records:
        nothing = f"Nothing you may open is named “{typed.strip()}”, and no record has exactly this key."
    return SearchView(
        shell=_place(who, "Search", SEARCH_PATH, ((SEARCH_FIELD, typed),)),
        typed=typed,
        records=records,
        names=tuple(NameLine(_named(who, each.kind, each.name), each.kind) for each in found.names),
        nothing=nothing,
        more="More are found than are shown. Type more of the name, or open the record from its dataset."
        if found.is_cut
        else None,
    )
