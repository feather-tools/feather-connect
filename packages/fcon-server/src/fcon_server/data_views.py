"""What the Data pages print: datasets, a dataset's slices and settings, a slice's versions, two compared, a record (#175).

Each view function takes what `fcon_server.data`'s `browsing`, `comparing` and `history` read and
gives a frozen dataclass of texts, addresses and forms, so the templates only print
(dashboard-pages). A slice goes by the words the business knows it by. A page of another subject
is linked only for a role that may open it. Personal values come here hidden already.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING
from urllib.parse import quote
from uuid import UUID

from fcon_server.catalog.known_settings import Kind, setting_named, settings_of
from fcon_server.catalog.operator_settings import COMPARISON_SCHEDULE, EntrySettings, InForce
from fcon_server.connection_views import connection_path
from fcon_server.data.browsing import DatasetHead, DatasetRow, DatasetsPage, SlicesPage, VersionLine, VersionsPage
from fcon_server.data.comparing import Change, Comparison, FieldDiff, RecordDiff
from fcon_server.data.history import History, OnRoute, RecordVersion
from fcon_server.flow_views import flow_path
from fcon_server.route_views import retrying_line
from fcon_server.run_views import (
    AFTER_FIELD,
    BEFORE_FIELD,
    DATA_PATH,
    DELIVERIES_PATH,
    ROUTES_PATH,
    Choice,
    Link,
    Shell,
    Who,
    address,
    shell,
    when,
)
from fcon_server.setting_views import Asked, SettingLine, SettingsPage, editable_line, shown_line
from fcon_server.users.rights import Action

if TYPE_CHECKING:  # the Triggers table's lines link to this module's pages
    from fcon_server.trigger_views import TriggerLine

EDITABLE = tuple(each.name for each in settings_of(Kind.DATASET))  # every setting of a dataset is changed on its page
# Query fields: the two versions compared and the one kind of change shown; the record's key, and where its history starts.
FROM_FIELD, TO_FIELD, ONLY_FIELD = "from", "to", "only"
KEY_FIELD, START_FIELD = "key", "start"
CHANGES: tuple[Change, ...] = ("added", "changed", "deleted")
NEXT, FIRST, OLDER, NEWEST = "Next", "First", "Older", "Newest"
SYNC_TAB = "Sync by ID"


def dataset_path(name: str) -> str:
    """A dataset's page, its slices."""
    return f"{DATA_PATH}/{quote(name, safe='')}"


def settings_path(name: str) -> str:
    """The page of a dataset's settings."""
    return f"{dataset_path(name)}/settings"


def setting_path(name: str, setting: str) -> str:
    """Where a setting's forms post."""
    return f"{settings_path(name)}/{setting}"


def slice_path(name: str, slice_id: UUID) -> str:
    """A slice's page, its versions."""
    return f"{dataset_path(name)}/slices/{slice_id}"


def compare_path(name: str, slice_id: UUID) -> str:
    """Where two versions of a slice are compared."""
    return f"{slice_path(name, slice_id)}/compare"


def record_path(name: str) -> str:
    """Where a dataset's record is followed by its key."""
    return f"{dataset_path(name)}/record"


def sync_path(name: str) -> str:
    """The page of a dataset's Sync by ID form, where it posts too."""
    return f"{dataset_path(name)}/sync"


def sync_answers_path(name: str, sync_id: UUID) -> str:
    """The page of a sync's answers."""
    return f"{dataset_path(name)}/syncs/{sync_id}"


def _compared(name: str, slice_id: UUID, first: int, second: int) -> str:
    """The address of two versions of the slice compared."""
    return address(compare_path(name, slice_id), ((FROM_FIELD, str(first)), (TO_FIELD, str(second))))


def record_address(name: str, key: str) -> str:
    """The address of the dataset's record of this key."""
    return address(record_path(name), ((KEY_FIELD, key),))


def dataset_crumbs(name: str, *further: Link) -> tuple[Link, ...]:
    """The way to a page of the dataset."""
    return (Link("Data", DATA_PATH), Link(name, dataset_path(name)), *further)


def dataset_tabs(name: str, *, may_sync: bool = False) -> tuple[tuple[str, str], ...]:
    """The pages of a dataset: its slices, its Sync by ID form when the caller `may_sync` it, and its settings."""
    sync = ((SYNC_TAB, sync_path(name)),) if may_sync else ()
    return (("Slices", dataset_path(name)), *sync, ("Settings", settings_path(name)))


def _seen(moment: datetime | None) -> str:
    """A time as the pages show it, or nothing."""
    return "" if moment is None else when(moment)


# -- the datasets ------------------------------------------------------------------------------


@dataclass(frozen=True)
class DatasetLine:
    """A dataset as the list shows it."""

    name: str
    href: str
    flows: str
    slices: int
    version: str
    last_changed: str
    note: str | None


@dataclass(frozen=True)
class DatasetsView:
    """The Data page: a page of the datasets, and the links to the first and the next."""

    shell: Shell
    lines: tuple[DatasetLine, ...]
    first: Link | None
    next: Link | None
    empty: str


def _dataset_line(row: DatasetRow) -> DatasetLine:
    """A dataset's row."""
    return DatasetLine(
        name=row.name,
        href=dataset_path(row.name),
        flows=", ".join(row.flows),
        slices=row.slices,
        version="never read" if row.last_version is None else str(row.last_version),
        last_changed=_seen(row.last_changed),
        note=None if row.is_in_code else "no longer in the code",
    )


_NO_DATASET = "No dataset yet. Datasets appear here once a package that declares one is switched on."


def datasets_view(who: Who, page: DatasetsPage, after: str | None) -> DatasetsView:
    """The Data page for `who`: the datasets after the name `after`."""
    fields = () if after is None else ((AFTER_FIELD, after),)
    return DatasetsView(
        shell=shell(who, current=DATA_PATH, heading="Data", path=DATA_PATH, fields=fields),
        lines=tuple(_dataset_line(row) for row in page.datasets),
        first=None if after is None else Link(FIRST, DATA_PATH),
        next=None if page.next is None else Link(NEXT, address(DATA_PATH, ((AFTER_FIELD, page.next),))),
        empty=_NO_DATASET if after is None else f"No dataset comes after {after}.",
    )


# -- a dataset's slices ------------------------------------------------------------------------


@dataclass(frozen=True)
class LinkedFact:
    """A fact of a header whose values may each lead to a page; one with no address is only text."""

    name: str
    links: tuple[Link, ...]


@dataclass(frozen=True)
class SliceLine:
    """A slice as its dataset's page shows it."""

    name: str
    href: str
    version: str
    records: int
    last_changed: str


@dataclass(frozen=True)
class DatasetView:
    """A dataset's page: what reads and sends it, its triggers, the box that follows a record, and a page of its slices."""

    shell: Shell
    facts: tuple[LinkedFact, ...]
    triggers: tuple[TriggerLine, ...]
    triggers_change: bool  # whether the Triggers table has a column of links: only when one of its lines has one
    record_action: str
    lines: tuple[SliceLine, ...]
    first: Link | None
    next: Link | None
    alert: str | None
    empty: str = "No slice yet. Slices appear here once the dataset has been read."


def dataset_facts(who: Who, head: DatasetHead) -> tuple[LinkedFact, ...]:
    """What a dataset's header says, each thing with its page for a role that may open it."""

    def linked(name: str, texts: Sequence[str], action: Action, path: partial[str]) -> LinkedFact:
        """The fact with a link per text for a role that may take the action."""
        return LinkedFact(name, tuple(Link(text, path(text) if who.may(action) else "") for text in texts))

    connections = [] if head.connection is None else [head.connection]
    shown = (
        linked("Flow", head.flows, Action.SEE_FLOWS, partial(flow_path)),
        linked("Read from", connections, Action.SEE_CONNECTIONS, partial(connection_path)),
        linked("Routes", head.routes, Action.SEE_DELIVERIES, partial(_route_path)),
        LinkedFact("Key", (Link(head.key, ""),)),
        LinkedFact("Slices are by", tuple(Link(each, "") for each in head.split_by)),
    )
    return tuple(each for each in shown if each.links)


def _route_path(name: str) -> str:
    """A route's page."""
    return f"{ROUTES_PATH}/{quote(name, safe='')}"


def dataset_view(  # noqa: PLR0913  # who, the page read, where it starts, a refusal, and two of the page's parts
    who: Who,
    page: SlicesPage,
    after: UUID | None = None,
    alert: str | None = None,
    *,
    may_sync: bool = False,
    triggers: Sequence[TriggerLine] = (),
) -> DatasetView:
    """A dataset's page for `who`: its slices after the slice `after`, with a refusal's text if any.

    `may_sync` shows the Sync by ID tab: `who` may sync records, and the dataset can be synced by id.
    `triggers` are the lines of its Triggers table (`fcon_server.trigger_views`).
    """
    name = page.dataset.name
    path = dataset_path(name)
    fields = () if after is None else ((AFTER_FIELD, str(after)),)
    return DatasetView(
        shell=shell(
            who,
            current=DATA_PATH,
            heading=name,
            path=path,
            crumbs=dataset_crumbs(name),
            fields=fields,
            tabs=dataset_tabs(name, may_sync=may_sync),
        ),
        facts=dataset_facts(who, page.dataset),
        triggers=tuple(triggers),
        triggers_change=any(line.change is not None for line in triggers),
        record_action=record_path(name),
        lines=tuple(
            SliceLine(
                each.name,
                slice_path(name, each.id),
                "" if each.version is None else str(each.version),
                each.records,
                _seen(each.last_changed),
            )
            for each in page.slices
        ),
        first=None if after is None else Link(FIRST, path),
        next=None if page.next is None else Link(NEXT, address(path, ((AFTER_FIELD, str(page.next)),))),
        alert=alert,
    )


# -- a dataset's settings ----------------------------------------------------------------------


@dataclass(frozen=True)
class DatasetSettingsView:
    """The page of a dataset's settings: each one in force and its source, with the form asked for."""

    shell: Shell
    settings: tuple[SettingLine, ...]
    asks_reason: bool
    notice: str | None
    alert: str | None


def _hint(setting: str) -> str:
    """What the setting's value is, for its field."""
    expected = setting_named(Kind.DATASET, setting).type.expected
    return f"{expected[:1].upper()}{expected[1:]}."


def _setting_line(page: SettingsPage, entry: EntrySettings, value: InForce, asked: Asked) -> SettingLine:
    """A setting changed on the dataset's page; a comparison's schedule on one that declares none is only cleared back."""
    line = editable_line(page, value, asked)
    if value.setting == COMPARISON_SCHEDULE and not entry.compares:
        return replace(line, edit_href=None, editing=None)
    return line


def dataset_settings_view(
    who: Who, entry: EntrySettings, asked: Asked, alert: str | None = None, *, may_sync: bool = False
) -> DatasetSettingsView:
    """The settings of a dataset for `who`, the form opened as `asked`; changed only by who may, and only while in the code.

    A full comparison's schedule is offered only where the code declares a comparison (`compare=`);
    elsewhere an operator's value left over is only cleared back.

    `may_sync` shows the Sync by ID tab, as on the dataset's page.
    """
    name = entry.name
    path = settings_path(name)
    page = SettingsPage(path, partial(setting_path, name), _hint, asks_reason=who.protected)
    may_change = who.may(Action.CHANGE_SETTINGS) and entry.is_in_code
    return DatasetSettingsView(
        shell=shell(
            who,
            current=DATA_PATH,
            heading=name,
            path=path,
            crumbs=dataset_crumbs(name, Link("Settings", path)),
            tabs=dataset_tabs(name, may_sync=may_sync),
        ),
        settings=tuple(
            _setting_line(page, entry, each, asked) if may_change else shown_line(each) for each in entry.settings
        ),
        asks_reason=who.protected,
        notice=f"Saved the change to {asked.changed}." if asked.changed in EDITABLE else None,
        alert=alert,
    )


# -- a slice's versions ------------------------------------------------------------------------


@dataclass(frozen=True)
class DeliveryState:
    """What came of a version on a route: its delivery's state, with its page for a role that may open it."""

    state: str
    route: Link


@dataclass(frozen=True)
class VersionShown:
    """A version as its slice's page shows it."""

    number: int
    note: str | None
    read_at: str
    added: int
    changed: int
    deleted: int
    set_aside: int
    deliveries: tuple[DeliveryState, ...]
    compare: Link | None


@dataclass(frozen=True)
class SliceView:
    """A slice's page: its records now, the form that compares two versions, and a page of its versions."""

    shell: Shell
    dataset: Link
    slice: str
    records: int
    last_version: int
    compare_action: str
    compare_from: int
    lines: tuple[VersionShown, ...]
    newest: Link | None
    older: Link | None
    alert: str | None
    note: str = "A read that finds nothing changed makes no version."
    empty: str = "No version yet."


def _version_shown(who: Who, name: str, slice_id: UUID, line: VersionLine) -> VersionShown:
    """A version's row for `who`."""
    may_open = who.may(Action.SEE_DELIVERIES)
    is_kept = line.state == "sealed"
    before = line.number - 1
    return VersionShown(
        number=line.number,
        note=None if is_kept else "records no longer kept",
        read_at=when(line.read_at),
        added=line.added,
        changed=line.changed,
        deleted=line.deleted,
        set_aside=line.set_aside,
        deliveries=tuple(
            DeliveryState(each.state, Link(each.route, f"{DELIVERIES_PATH}/{each.delivery_id}" if may_open else ""))
            for each in line.deliveries
        ),
        compare=Link(f"Compare with {before}", _compared(name, slice_id, before, line.number)) if is_kept else None,
    )


def slice_view(who: Who, page: VersionsPage, before: int | None = None, alert: str | None = None) -> SliceView:
    """A slice's page for `who`: its versions older than `before`, with a refusal's text if any."""
    name, path = page.dataset.name, slice_path(page.dataset.name, page.slice_id)
    return SliceView(
        shell=shell(
            who,
            current=DATA_PATH,
            heading=f"{name}, {page.slice_name}",
            path=path,
            crumbs=dataset_crumbs(name, Link(page.slice_name, path)),
            fields=() if before is None else ((BEFORE_FIELD, str(before)),),
        ),
        dataset=Link(name, dataset_path(name)),
        slice=page.slice_name,
        records=page.records,
        last_version=page.last_version,
        compare_action=compare_path(name, page.slice_id),
        compare_from=max(page.last_version - 1, 0),
        lines=tuple(_version_shown(who, name, page.slice_id, each) for each in page.versions),
        newest=None if before is None else Link(NEWEST, path),
        older=None if page.older is None else Link(OLDER, address(path, ((BEFORE_FIELD, str(page.older)),))),
        alert=alert,
    )


# -- two versions compared ---------------------------------------------------------------------


@dataclass(frozen=True)
class FieldShown:
    """A field that differs, at both versions; `is_hidden` when both are hidden, so that the page says it changed."""

    name: str
    before: str
    after: str
    is_hidden: bool


@dataclass(frozen=True)
class RecordShown:
    """A record that differs: its key, its page, what happened to it, and each field."""

    key: str
    href: str
    change: str
    fields: tuple[FieldShown, ...]


@dataclass(frozen=True)
class CompareView:
    """Two versions of a slice compared: how many records differ, which kind is shown, and a page of them."""

    shell: Shell
    first_version: int
    second_version: int
    counts: tuple[tuple[str, int], ...]
    action: str
    choices: tuple[Choice, ...]
    records: tuple[RecordShown, ...]
    first: Link | None
    next: Link | None
    hidden: str | None
    alert: str | None
    empty: str = "No record differs between the two."


def _field_shown(change: Change, each: FieldDiff, *, is_hidden: bool) -> FieldShown:
    """A field's two sides; a field a changed record had not reads `none`, and a record's missing side is blank."""
    nothing = "none" if change == "changed" else ""
    return FieldShown(each.name, each.before or nothing, each.after or nothing, is_hidden=is_hidden)


def _record_shown(name: str, record: RecordDiff, hidden: Sequence[str]) -> RecordShown:
    """A record that differs, as the page shows it."""
    fields = tuple(
        _field_shown(record.change, each, is_hidden=each.name in hidden and record.change == "changed")
        for each in record.fields
    )
    return RecordShown(record.key, record_address(name, record.key), record.change, fields)


def compare_view(who: Who, found: Comparison) -> CompareView:
    """Two versions compared, for `who`, or why they can't be."""
    name, asked = found.dataset.name, found.asked
    path, slice_at = compare_path(name, found.slice_id), slice_path(name, found.slice_id)
    pair = ((FROM_FIELD, str(asked.first)), (TO_FIELD, str(asked.second)))
    narrowed = pair if asked.only is None else (*pair, (ONLY_FIELD, asked.only))
    here = narrowed if asked.after is None else (*narrowed, (AFTER_FIELD, asked.after))
    both = f"{asked.first} and {asked.second}"
    return CompareView(
        shell=shell(
            who,
            current=DATA_PATH,
            heading=f"{name}, {found.slice_name}: versions {both}",
            path=path,
            crumbs=dataset_crumbs(name, Link(found.slice_name, slice_at), Link(both, address(path, pair))),
            fields=here,
        ),
        first_version=asked.first,
        second_version=asked.second,
        counts=tuple((each.capitalize(), found.counts.get(each, 0)) for each in CHANGES),
        action=path,
        choices=(
            Choice("", "all changes", asked.only is None),
            *(Choice(each, each, asked.only == each) for each in CHANGES),
        ),
        records=tuple(_record_shown(name, each, found.hidden) for each in found.records),
        first=None if asked.after is None else Link(FIRST, address(path, narrowed)),
        next=None if found.next is None else Link(NEXT, address(path, (*narrowed, (AFTER_FIELD, found.next)))),
        hidden=f"Personal fields show as ****: {', '.join(found.hidden)}." if found.hidden else None,
        alert=None if found.problem is None else f"These versions can't be compared: {found.problem.rstrip('.')}.",
    )


# -- one record --------------------------------------------------------------------------------


@dataclass(frozen=True)
class RouteLine:
    """What came of the record on a route; `more` says what a refused one waits for."""

    route: Link
    sent_as: str
    dest_id: str
    outcome: str
    state: str
    more: str
    reason: str
    at: str
    href: str


@dataclass(frozen=True)
class HistoryLine:
    """A version that changed the record, with the page of what it changed."""

    number: int
    href: str
    slice: str
    change: str
    what: str
    read_at: str


@dataclass(frozen=True)
class RecordView:
    """A record followed: where it is, its fields, what came of it on each route, and a page of its history."""

    shell: Shell
    dataset: Link
    slice: Link
    state: str
    last_changed: int
    fields_heading: str
    fields: tuple[tuple[str, str], ...]
    routes: tuple[RouteLine, ...]
    lines: tuple[HistoryLine, ...]
    newest: Link | None
    further: Link | None
    ended: str | None
    no_fields: str
    no_routes: str = "The dataset has no route."
    empty: str = "No version looked through here changed the record."


def _route_line(who: Who, each: OnRoute) -> RouteLine:
    """What came of the record on a route, for `who`."""
    outcome, _, more = each.outcome.partition("; ")
    return RouteLine(
        route=Link(each.route, _route_path(each.route) if who.may(Action.SEE_DELIVERIES) else ""),
        sent_as=each.sent_as or "",
        dest_id=each.dest_id or "",
        outcome=outcome,
        state=outcome.split(" ", 1)[0],
        more=more,
        reason=retrying_line(each.retrying) if each.retrying else each.reason or "",
        at=_seen(each.at),
        href="" if each.delivery_id is None else f"{DELIVERIES_PATH}/{each.delivery_id}",
    )


def _history_line(name: str, each: RecordVersion) -> HistoryLine:
    """A version of the record's history."""
    if each.moved_from is not None:
        what = f"moved from {each.moved_from}"
    elif each.differs is None:
        what = "see its version"
    else:
        what = ", ".join(each.differs)
    href = _compared(name, each.slice_id, each.number - 1, each.number)
    return HistoryLine(each.number, href, each.slice_name, each.change, what, when(each.read_at))


def record_view(who: Who, found: History, start: str = "") -> RecordView:
    """A record's page for `who`, its history from the place `start` back."""
    name, path = found.dataset.name, record_path(found.dataset.name)
    key = ((KEY_FIELD, found.key),)
    further = None if found.further is None else address(path, (*key, (START_FIELD, found.further.text())))
    return RecordView(
        shell=shell(
            who,
            current=DATA_PATH,
            heading=f"Record {found.key}",
            path=path,
            crumbs=dataset_crumbs(name, Link(found.key, address(path, key))),
            fields=(*key, (START_FIELD, start)),
        ),
        dataset=Link(name, dataset_path(name)),
        slice=Link(found.slice_name, slice_path(name, found.slice_id)),
        state="present" if found.is_present else "deleted",
        last_changed=found.last_changed_by,
        fields_heading="The record now" if found.is_present else "The record as it was deleted",
        fields=tuple(found.fields.items()),
        routes=tuple(_route_line(who, each) for each in found.routes),
        lines=tuple(_history_line(name, each) for each in found.versions),
        newest=Link(NEWEST, address(path, key)) if start else None,
        further=None if further is None else Link("Look further back", further),
        ended=found.ended,
        no_fields=found.no_fields or "Its fields are no longer kept.",
    )
