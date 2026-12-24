"""Record counts over a period, for the pages (R7.9, R7.23; dashboard-pages, design decision 6).

What was read in the period: new, changed and deleted records from the versions sealed in it;
unchanged ones from the read tasks that ended in it, since a read that finds nothing new keeps no
version (a read made from the command line has no task, so its unchanged records count nowhere); and
the records set aside as they were read. And what has become by now of the deliveries made in it:
applied, already current, refused, still set aside, failed, and what waits, for a person, a parent
record or its turn. So a day's numbers belong to each other. Days are in UTC.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from uuid import UUID

from fcon_server.catalog.known_settings import Kind
from fcon_server.dashboard.in_code import Entry, entries_in_code
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require

type Named = Literal["today", "24h", "day"]


@dataclass(frozen=True)
class Period:
    """The period counted: how it was asked for, and its start and end, the end left out; `lacks_day` when a day was asked for and none written."""

    named: Named
    starts_at: datetime
    ends_at: datetime
    lacks_day: bool = False


def period_of(named: str, day: str, now: datetime) -> Period:
    """The period an address names: the last 24 hours, the day written, or today in UTC, which stands for anything else.

    A day not finished ends now.
    """
    if named == "24h":
        return Period("24h", now - timedelta(hours=24), now)
    today = now.astimezone(UTC).date()
    chosen = _day(day) if named == "day" else None
    start = datetime.combine(chosen or today, time(), UTC)
    ends_at = min(start + timedelta(days=1), max(now, start))
    return Period("today" if chosen is None else "day", start, ends_at, lacks_day=named == "day" and chosen is None)


def _day(text: str) -> date | None:
    """The date written, or None for a text that is none; the calendar's very last day has no end, so is none either."""
    try:
        found = date.fromisoformat(text)
    except ValueError:
        return None
    return None if found == date.max else found


@dataclass(frozen=True)
class Received:
    """The records read of a dataset: new, changed, deleted, unchanged, and set aside as they were read."""

    new: int = 0
    changed: int = 0
    deleted: int = 0
    unchanged: int = 0
    set_aside: int = 0


@dataclass(frozen=True)
class Sent:
    """What became of the records a route was given: `still_set_aside` for someone to send again or dismiss; `waiting` for any reason."""

    applied: int = 0
    already_current: int = 0
    refused: int = 0
    still_set_aside: int = 0
    waiting: int = 0
    failed: int = 0


@dataclass(frozen=True)
class DatasetCount:
    """A dataset's records received, and whether the code still declares it."""

    dataset: str
    received: Received
    is_in_code: bool = True


@dataclass(frozen=True)
class RouteCount:
    """A route's records, with the dataset it sends."""

    route: str
    dataset: str
    sent: Sent


@dataclass(frozen=True)
class FlowCount:
    """A flow's records: those of the dataset it reads, and those of its routes together."""

    flow: str
    received: Received
    sent: Sent


@dataclass(frozen=True)
class Counts:
    """The period's counts, by flow, dataset and route and in all, and every flow's name.

    A dataset two flows read counts once in all. A dataset the code no longer declares keeps its name,
    and a route it no longer declares counts in the total only.
    """

    period: Period
    flows: tuple[FlowCount, ...]
    datasets: tuple[DatasetCount, ...]
    routes: tuple[RouteCount, ...]
    received: Received
    sent: Sent
    flow_names: tuple[str, ...]


@dataclass(frozen=True)
class _OfDataset(Received):
    """A dataset's counts as a query gives them, by its id."""

    dataset_id: UUID = field(kw_only=True)


@dataclass(frozen=True)
class _OfRoute(Sent):
    """A route's counts as the query gives them, by its id."""

    route_id: UUID = field(kw_only=True)


@dataclass(frozen=True)
class _Unchanged:
    """The records a dataset's reads found unchanged."""

    dataset: str
    unchanged: int


_VERSIONS = """
    SELECT dataset_id, sum(added)::bigint AS new, sum(changed)::bigint AS changed, sum(deleted)::bigint AS deleted
    FROM fcon.version
    WHERE tenant_id = %(tenant_id)s AND sealed_at >= %(starts_at)s AND sealed_at < %(ends_at)s
        AND state IN ('sealed', 'lost', 'expired')
    GROUP BY dataset_id
"""
# A read task is of its flow, whose definition names the dataset it reads.
_UNCHANGED = """
    SELECT d.definition ->> 'dataset' AS dataset, sum(t.records_unchanged)::bigint AS unchanged
    FROM fcon.task t
    JOIN fcon.catalog_entry e ON e.tenant_id = %(tenant_id)s AND e.id = t.flow_id
    JOIN fcon.catalog_definition d
        ON d.tenant_id = %(tenant_id)s AND d.package_version_id = e.package_version_id AND d.entry_id = e.id
    WHERE t.tenant_id = %(tenant_id)s AND t.kind = 'read' AND t.state = 'done'
        AND t.updated_at >= %(starts_at)s AND t.updated_at < %(ends_at)s
        AND t.records_unchanged > 0 AND d.definition ->> 'dataset' IS NOT NULL
    GROUP BY d.definition ->> 'dataset'
"""
_SET_ASIDE_AT_READ = """
    SELECT dataset_id, count(*) AS set_aside FROM fcon.set_aside_record
    WHERE tenant_id = %(tenant_id)s AND route_id IS NULL
        AND created_at >= %(starts_at)s AND created_at < %(ends_at)s
    GROUP BY dataset_id
"""
# How many records a delivery not ended is of: its version's changes; the records released to it, or
# sent again; or, for one of a slice's whole state, the slice's records now. Those not answered yet
# wait, or failed with it. `delivery` counts its own answers and the records it holds back. The
# records held back and set aside are each read once and joined to the period's deliveries: one
# delivery may have most of them, and a look at them for each delivery would read them all every time.
_ROUTES = """
    WITH made AS (
        SELECT d.id, d.route_id, d.state, d.applied, d.already_current, d.refused,
            CASE
                WHEN d.state NOT IN ('waiting', 'applying', 'held', 'failed') THEN 0
                WHEN d.content = 'changes' THEN (
                    SELECT v.added + v.changed + v.deleted FROM fcon.version v
                    WHERE v.tenant_id = %(tenant_id)s AND v.id = d.version_id)
                WHEN d.content = 'state' THEN (
                    SELECT count(*) FROM fcon.record_state r
                    WHERE r.tenant_id = %(tenant_id)s AND r.partition_id = d.partition_id AND r.is_present)
                ELSE (
                    SELECT count(*) FROM fcon.waiting_record w
                    WHERE w.tenant_id = %(tenant_id)s AND w.released_delivery_id = d.id
                ) + (
                    SELECT count(*) FROM fcon.set_aside_record s
                    WHERE s.tenant_id = %(tenant_id)s AND s.released_delivery_id = d.id)
            END - (d.applied + d.already_current + d.refused + d.replaced
                + d.waiting_for_approval + d.waiting_for_parent + d.waiting_for_earlier) AS unanswered
        FROM fcon.delivery d
        WHERE d.tenant_id = %(tenant_id)s AND d.created_at >= %(starts_at)s AND d.created_at < %(ends_at)s
    ), held_back AS (
        SELECT w.delivery_id, count(*) AS records FROM fcon.waiting_record w JOIN made ON made.id = w.delivery_id
        WHERE w.tenant_id = %(tenant_id)s AND w.state = 'waiting' GROUP BY w.delivery_id
    ), set_aside AS (
        SELECT s.delivery_id, count(*) AS records FROM fcon.set_aside_record s JOIN made ON made.id = s.delivery_id
        WHERE s.tenant_id = %(tenant_id)s AND s.state = 'open' GROUP BY s.delivery_id
    )
    SELECT made.route_id, sum(made.applied)::bigint AS applied, sum(made.already_current)::bigint AS already_current,
        sum(made.refused)::bigint AS refused, coalesce(sum(set_aside.records), 0)::bigint AS still_set_aside,
        (coalesce(sum(held_back.records), 0)
            + coalesce(sum(greatest(made.unanswered, 0)) FILTER (WHERE made.state <> 'failed'), 0))::bigint AS waiting,
        coalesce(sum(greatest(made.unanswered, 0)) FILTER (WHERE made.state = 'failed'), 0)::bigint AS failed
    FROM made
    LEFT JOIN held_back ON held_back.delivery_id = made.id
    LEFT JOIN set_aside ON set_aside.delivery_id = made.id
    GROUP BY made.route_id
"""


@dataclass(frozen=True)
class _Dataset:
    """A dataset's name, whether the code still declares it or not."""

    id: UUID
    name: str


_DATASETS = "SELECT id, name FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND kind = 'dataset'"


def _received(tx: Transaction, params: Mapping[str, object]) -> dict[str, Received]:
    """What was read in the period of each dataset, by name, those the code no longer declares included."""
    names = {each.id: each.name for each in tx.fetch_all(_Dataset, _DATASETS)}
    found: dict[str, Received] = {}

    def add(dataset: str, more: Received) -> None:
        """Adds to the dataset's counts."""
        found[dataset] = _added([found.get(dataset, Received()), more])

    for row in tx.fetch_all(_OfDataset, _VERSIONS, params) + tx.fetch_all(_OfDataset, _SET_ASIDE_AT_READ, params):
        counted = Received(row.new, row.changed, row.deleted, row.unchanged, row.set_aside)
        add(names[row.dataset_id], counted)
    for each in tx.fetch_all(_Unchanged, _UNCHANGED, params):
        add(each.dataset, Received(unchanged=each.unchanged))
    return found


def _added(counts: Iterable[Received]) -> Received:
    """The counts received, together."""
    return _sum(counts, lambda values: Received(*values), Received())


def _sent(counts: Iterable[Sent]) -> Sent:
    """The counts sent, together."""
    return _sum(counts, lambda values: Sent(*values), Sent())


def _sum[T: (Received, Sent)](counts: Iterable[T], made: Callable[[list[int]], T], none: T) -> T:
    """The counts added up, field by field; `none` for no count."""
    rows = [list(vars(each).values()) for each in counts]
    return made([sum(column) for column in zip(*rows, strict=True)]) if rows else none


def counts(store: Store, caller: Caller, period: Period, flow: str | None = None) -> Counts:
    """The record counts of the period, of everything or of the flow named `flow`; for anyone who may see the overview."""
    require(store, caller, Action.SEE_OVERVIEW)
    params = {"starts_at": period.starts_at, "ends_at": period.ends_at}
    with store.transaction(caller.context) as tx:
        entries = entries_in_code(tx)
        received = _received(tx, params)
        of_route = {row.route_id: _own(row) for row in tx.fetch_all(_OfRoute, _ROUTES, params)}
    flows = [each for each in entries if each.kind == Kind.FLOW]
    chosen = [each for each in flows if flow in (None, each.name)]
    in_code = _known(entries, Kind.DATASET)
    datasets = {each.dataset for each in chosen} if flow is not None else in_code | set(received)
    routes = [each for each in entries if each.kind == Kind.ROUTE and flow in (None, each.definition.get("flow"))]
    by_dataset = {
        name: received.get(name, Received()) for name in sorted(name for name in datasets if name is not None)
    }
    sent = {each.id: of_route.get(each.id, Sent()) for each in routes}
    gone = [] if flow is not None else [own for route_id, own in of_route.items() if route_id not in sent]
    return Counts(
        period,
        tuple(
            FlowCount(each.name, by_dataset.get(each.dataset or "", Received()), _of(each, routes, sent))
            for each in chosen
        ),
        tuple(DatasetCount(name, counted, name in in_code) for name, counted in by_dataset.items()),
        tuple(RouteCount(each.name, each.dataset or "", sent[each.id]) for each in routes),
        _added(by_dataset.values()),
        _sent([*sent.values(), *gone]),
        tuple(each.name for each in flows),
    )


def _own(row: _OfRoute) -> Sent:
    """A route's counts without its id."""
    return Sent(row.applied, row.already_current, row.refused, row.still_set_aside, row.waiting, row.failed)


def _known(entries: Sequence[Entry], kind: Kind) -> set[str]:
    """The names of the entries of a kind."""
    return {each.name for each in entries if each.kind == kind}


def _of(flow: Entry, routes: Sequence[Entry], sent: Mapping[UUID, Sent]) -> Sent:
    """What the flow's routes sent, together."""
    return _sent(sent[each.id] for each in routes if each.definition.get("flow") == flow.name)
