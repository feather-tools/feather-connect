"""What the hub already records that readiness reads (events-and-readiness, design decision 6), for one flow.

`read_facts` reads, in the flow's tenant, the datasets it waits for and their settings in force,
their slices with when each was last read, each dataset's last read, the pushed events by period,
the deliveries still open on the routes named (read last), and the flow's period rows. `FlowFacts` then gives
the periods to check (`keys`) and, for each, what the rules in `readiness_rules` take (`seen`).
Reads only: `fcon_server.events.readiness` writes.
"""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import cached_property
from typing import Any, cast
from uuid import UUID

from fcon_server.catalog.known_settings import Kind, setting_named
from fcon_server.events.readiness_rules import (
    ChangeKind,
    EventsSeen,
    Period,
    PeriodLength,
    Seen,
    SliceSeen,
    Waited,
    period_of,
    periods_over,
)
from fcon_server.store.transaction import Transaction

RECENT = timedelta(days=7)  # the periods of data read or pushed this recently are checked (decision 6)
_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}  # a length of time's unit, as `known_settings.Length` spells it
_CHANGE_KINDS: Mapping[str, ChangeKind] = {"cursor": "cursor", "events": "events"}  # anything else is read whole


def length_of(text: str) -> timedelta:
    """A length of time as the catalog's settings spell it (`90s`, `15m`, `12h`, `3d`)."""
    return timedelta(seconds=int(text[:-1]) * _SECONDS[text[-1]])


@dataclass(frozen=True)
class WaitingFlow:
    """A flow in the code that waits for its data, as the leader's scan gives it (`readiness_flows`).

    `ready` is its catalog item's `ready` (`fcon_sdk.catalog`); `slices` its table of slices' rows,
    or None; `chosen` its settings, the code's with the operator's over them.
    """

    tenant_id: str
    flow_id: UUID
    name: str
    package_version: str
    ready: dict[str, Any]
    slices: list[dict[str, Any]] | None
    chosen: dict[str, str]

    def setting(self, name: str) -> str:
        """The value in force of the flow's setting `name`."""
        return self.chosen.get(name, setting_named(Kind.FLOW, name).default)

    @property
    def length(self) -> PeriodLength:
        """Its period: an hour or a day."""
        return "hour" if self.ready.get("period") == "hour" else "day"

    @property
    def time_zone(self) -> str:
        """The time zone its periods are cut in."""
        return str(self.ready.get("time_zone") or "UTC")

    @property
    def split(self) -> str | None:
        """The partition field it is split by, or None."""
        split = self.ready.get("split")
        return None if split is None else str(split)

    @property
    def quiet(self) -> timedelta:
        """How long a pushed dataset must have had no event before its period counts as in."""
        quiet = self.ready.get("quiet")
        return timedelta(0) if quiet is None else length_of(str(quiet))

    @property
    def waits_for(self) -> list[tuple[str, str | None]]:
        """Each dataset it waits for by full name, with the route it must be delivered through, or None."""
        # Any: the catalog's own JSON, written by `fcon_sdk.catalog`
        items = cast(list[dict[str, Any]], self.ready.get("datasets", []))
        return [(str(item["dataset"]), None if item.get("route") is None else str(item["route"])) for item in items]

    def run_slice(self, split_value: str) -> dict[str, str] | None:
        """The slice a firing's run takes: the split value, when the flow's table of slices is split by its field."""
        if not self.slices or self.split is None:
            return None
        # Any: each row's `values`, as the catalog wrote them
        fields = cast(dict[str, Any], self.slices[0].get("values", {}))
        return {self.split: split_value} if self.split in fields else None

    def missing_row(self, split_value: str) -> str | None:
        """What a period of `split_value` waits for when its run's slice is not a row of the flow's table, else None.

        Such a run could only fail, so the period waits, saying so (#37 review F12).
        """
        wanted = self.run_slice(split_value)
        if wanted is None:
            return None
        # Any: each row's `values`, as the catalog wrote them
        rows = [cast(dict[str, Any], row.get("values", {})) for row in self.slices or []]
        if any(str(row.get(field)) == value for row in rows for field, value in wanted.items()):
            return None
        return f"{self.split} {split_value} to be a row of the flow's table of slices"


@dataclass(frozen=True)
class PeriodRow:
    """A period's row as the check reads it, and whether its last firing's run failed or was cancelled."""

    id: UUID
    starts_at: datetime
    ends_at: datetime
    split_value: str
    state: str
    is_closed: bool
    waiting_for: list[str]
    firing: int
    tries: int
    fired_at: datetime | None
    row_version: int
    run_state: str | None

    @property
    def run_ended_badly(self) -> bool:
        """Whether its last firing's run failed or was cancelled, so it fires again (#42 round 2)."""
        return self.state == "fired" and self.run_state in ("failed", "cancelled")

    @property
    def run_going(self) -> bool:
        """Whether its last firing's run is still queued or running."""
        return self.run_state in ("queued", "running")


@dataclass(frozen=True)
class _Dataset:
    """A waited dataset in the catalog: its id, name, change detection, settings in force, and whether read per row."""

    id: UUID
    name: str
    change: str | None
    chosen: dict[str, str]
    read_per_slice: bool
    row_field: str | None
    row_names: list[str]

    def setting(self, name: str) -> str:
        """The value in force of the dataset's setting `name`."""
        return self.chosen.get(name, setting_named(Kind.DATASET, name).default)


@dataclass(frozen=True)
class _Slice:
    """A slice of a waited dataset: its dataset, split value, values, bounds, last read, and latest sealed read."""

    id: UUID
    dataset_id: UUID
    split_value: str
    values: dict[str, Any]
    starts_at: datetime | None
    ends_at: datetime | None
    last_read_at: datetime | None
    last_version_read_at: datetime | None


@dataclass(frozen=True)
class _Progress:
    """A dataset's last sealed read, as its progress row keeps it."""

    dataset_id: UUID
    last_read_at: datetime | None


@dataclass(frozen=True)
class _Open:
    """A slice with a delivery to a route still waiting, applying, failed or held."""

    route_id: UUID
    partition_id: UUID


@dataclass(frozen=True)
class _Events:
    """A pushed dataset's events of one period start and split value, and when the latest of them was stored."""

    dataset_id: UUID
    starts_at: datetime
    split_value: str
    count: int
    open: int
    last_sealed_read_at: datetime | None
    last_stored_at: datetime


@dataclass(frozen=True)
class _LastEvent:
    """When a pushed dataset's latest event was stored."""

    dataset_id: UUID
    last_stored_at: datetime


@dataclass(frozen=True)
class _Route:
    """A route in the code by its full name: its id, the full name of the dataset it carries, and whether it is on."""

    id: UUID
    name: str
    dataset: str | None
    is_on: bool


_DATASETS = """
    SELECT e.id, e.name, d.definition -> 'change' ->> 'kind' AS change,
        coalesce(d.definition -> 'settings', '{}'::jsonb) || coalesce(o.chosen, '{}'::jsonb) AS chosen,
        d.definition -> 'slices' IS NOT NULL AS read_per_slice, d.definition -> 'slices' ->> 'field' AS row_field,
        coalesce(jsonb_path_query_array(d.definition, '$.slices.rows[*].name'), '[]'::jsonb) AS row_names
    FROM fcon.catalog_entry e
    JOIN fcon.catalog_definition d
        ON d.tenant_id = e.tenant_id AND d.package_version_id = e.package_version_id AND d.entry_id = e.id
    LEFT JOIN LATERAL (
        SELECT jsonb_object_agg(s.setting, s.value) AS chosen FROM fcon.operator_setting s
        WHERE s.tenant_id = %(tenant_id)s AND s.entry_id = e.id AND s.value IS NOT NULL
    ) o ON true
    WHERE e.tenant_id = %(tenant_id)s AND d.tenant_id = %(tenant_id)s AND e.kind = 'dataset' AND e.name = ANY(%(names)s)
"""

# A route's `on` in force: the operator's, else the code's, else on (`known_settings`).
_ROUTES = """
    SELECT e.id, e.name, d.definition ->> 'dataset' AS dataset,
        coalesce(o.value, d.definition -> 'settings' ->> 'on', 'on') = 'on' AS is_on
    FROM fcon.catalog_entry e
    JOIN fcon.catalog_definition d
        ON d.tenant_id = e.tenant_id AND d.package_version_id = e.package_version_id AND d.entry_id = e.id
    LEFT JOIN fcon.operator_setting o
        ON o.tenant_id = %(tenant_id)s AND o.entry_id = e.id AND o.setting = 'on' AND o.value IS NOT NULL
    WHERE e.tenant_id = %(tenant_id)s AND d.tenant_id = %(tenant_id)s AND e.kind = 'route' AND e.is_in_code
        AND e.name = ANY(%(names)s)
"""

# Every slice of the waited datasets, its split value '' when the flow has no split.
_SLICES = """
    SELECT p.id, p.dataset_id, coalesce(p.values ->> %(split)s, '') AS split_value, p.values,
        p.starts_at, p.ends_at, p.last_read_at, v.last_version_read_at
    FROM fcon.partition p
    LEFT JOIN (
        SELECT partition_id, max(read_started_at) AS last_version_read_at FROM fcon.version
        WHERE tenant_id = %(tenant_id)s AND dataset_id = ANY(%(ids)s) AND state = 'sealed'
        GROUP BY partition_id
    ) v ON v.partition_id = p.id
    WHERE p.tenant_id = %(tenant_id)s AND p.dataset_id = ANY(%(ids)s)
"""

_PROGRESS = """
    SELECT dataset_id, last_read_at FROM fcon.dataset_progress
    WHERE tenant_id = %(tenant_id)s AND dataset_id = ANY(%(ids)s)
"""


@dataclass(frozen=True)
class _Closure:
    """The time a dataset's source closed through (webhooks decision 7)."""

    dataset_id: UUID
    closed_through: datetime


_CLOSURES = """
    SELECT dataset_id, closed_through FROM fcon.dataset_closure
    WHERE tenant_id = %(tenant_id)s AND dataset_id = ANY(%(ids)s)
"""

_OPEN_DELIVERIES = """
    SELECT DISTINCT route_id, partition_id FROM fcon.delivery
    WHERE tenant_id = %(tenant_id)s AND route_id = ANY(%(routes)s)
        AND state IN ('waiting', 'applying', 'failed', 'held')
"""

# The pushed events by the period holding each one's own time, else the time it was stored.
_EVENTS = """
    SELECT e.dataset_id, date_trunc(%(length)s, coalesce(e.event_time, e.created_at), %(time_zone)s) AS starts_at,
        coalesce(p.values ->> %(split)s, '') AS split_value, count(*) AS count,
        count(*) FILTER (WHERE e.state <> 'done') AS open, max(v.read_started_at) AS last_sealed_read_at,
        max(e.created_at) AS last_stored_at
    FROM fcon.inbox_event e
    JOIN fcon.partition p ON p.tenant_id = %(tenant_id)s AND p.id = e.partition_id
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = e.version_id AND v.state = 'sealed'
    WHERE e.tenant_id = %(tenant_id)s AND e.dataset_id = ANY(%(ids)s)
    GROUP BY 1, 2, 3
"""

_LAST_EVENTS = """
    SELECT dataset_id, max(created_at) AS last_stored_at FROM fcon.inbox_event
    WHERE tenant_id = %(tenant_id)s AND dataset_id = ANY(%(ids)s)
    GROUP BY dataset_id
"""

# The flow's periods still to fire, those of the starts given, and those whose firing's run went badly.
_PERIODS = """
    SELECT r.id, r.starts_at, r.ends_at, r.split_value, r.state, r.is_closed, r.waiting_for, r.firing, r.tries,
        r.fired_at, r.row_version, run.state AS run_state
    FROM fcon.readiness_period r
    LEFT JOIN fcon.run run ON run.tenant_id = %(tenant_id)s AND run.id = r.run_id
    WHERE r.tenant_id = %(tenant_id)s AND r.flow_id = %(flow_id)s
        AND (r.state IN ('waiting', 'ready', 'late') OR r.starts_at = ANY(%(starts)s)
            OR (r.state = 'fired' AND run.state IN ('failed', 'cancelled')))
"""


@dataclass(frozen=True)
class _LastFiring:
    """When the flow last fired, any period."""

    fired_at: datetime | None


_LAST_FIRING = """
    SELECT max(fired_at) AS fired_at FROM fcon.readiness_period WHERE tenant_id = %(tenant_id)s AND flow_id = %(flow_id)s
"""

type Key = tuple[datetime, str]  # a period's start and split value


@dataclass
class FlowFacts:
    """What the hub recorded for one flow's check: its waited datasets, their slices, events and deliveries.

    `ids` maps each waited dataset's full name to its id (none for a name not in the catalog);
    `unread_rows` each dataset read from a table's field and its rows with no slice yet;
    `rows` holds the flow's period rows by start and split value; `closures` each dataset's time its
    source closed through, for one that said one.
    """

    flow: WaitingFlow
    now: datetime
    waited: list[Waited]
    ids: dict[str, UUID]
    routes: dict[str, _Route]
    slices: list[_Slice]
    progress: dict[UUID, datetime | None]
    open_deliveries: set[tuple[UUID, UUID]]
    events: dict[tuple[UUID, datetime, str], _Events]
    last_events: dict[UUID, datetime]
    unread_rows: dict[UUID, tuple[str, list[str]]] = field(default_factory=dict[UUID, tuple[str, list[str]]])
    rows: dict[Key, PeriodRow] = field(default_factory=dict[Key, PeriodRow])
    last_fired_at: datetime | None = None
    closures: dict[UUID, datetime] = field(default_factory=dict[UUID, datetime])

    def period(self, starts_at: datetime) -> Period:
        """The flow's period starting at `starts_at`."""
        return period_of(starts_at, self.flow.length, self.flow.time_zone)

    def periods_to_check(self) -> list[Key]:
        """The periods to check, oldest first: those of recent data, each with every split value seen, and every row."""
        starts = self._recent_starts()
        values = self._split_values()
        found = {(start, value) for start in starts for value in values} | set(self.rows)
        return sorted(found)

    def _split_values(self) -> set[str]:
        """Every split value of the waited datasets' slices and events; the one value '' when the flow has no split."""
        if self.flow.split is None:
            return {""}
        return {each.split_value for each in self.slices} | {split for _, _, split in self.events}

    def _recent_starts(self) -> set[datetime]:
        """The starts of the periods holding data read or pushed in the last `RECENT`: events by when they were stored."""
        starts = {start for (_, start, _), each in self.events.items() if self.now - each.last_stored_at <= RECENT}
        pushed = {
            self.ids[waited.name] for waited in self.waited if waited.change == "events" and waited.name in self.ids
        }
        for each in self.slices:
            if each.dataset_id in pushed or each.last_read_at is None or self.now - each.last_read_at > RECENT:
                continue
            starts |= {period.starts_at for period in self._periods_of(each, each.last_read_at)}
        return starts

    def _periods_of(self, each: _Slice, last_read_at: datetime) -> list[Period]:
        """The periods a slice's data falls in: those its bounds overlap.

        A slice not cut by time can't say: it gives the period holding its last read, less the
        longest look back, and the one before, so periods are found as data is read.
        """
        flow = self.flow
        if each.starts_at is not None and each.ends_at is not None:
            return periods_over(each.starts_at, each.ends_at, flow.length, flow.time_zone)
        look_back = max((waited.look_back for waited in self.waited), default=timedelta(0))
        latest = self.period(last_read_at - look_back)
        return [self.period(latest.starts_at - timedelta(seconds=1)), latest]

    @cached_property
    def _slices_by_value(self) -> dict[tuple[UUID, str], list[_Slice]]:
        """The slices by dataset and split value, so each period finds its own without scanning all (#37 adversarial B10)."""
        found: dict[tuple[UUID, str], list[_Slice]] = {}
        for each in self.slices:
            found.setdefault((each.dataset_id, each.split_value), []).append(each)
        return found

    def seen(self, waited: Waited, key: Key) -> Seen:
        """What was recorded of `waited` for the period starting at `key`'s start, and `key`'s split value."""
        dataset_id = self.ids.get(waited.name)
        if dataset_id is None:
            return Seen()
        starts_at, split_value = key
        period = self.period(starts_at)
        of_value = self._slices_by_value.get((dataset_id, split_value), [])
        slices = [each for each in of_value if period.overlaps(each.starts_at, each.ends_at)]
        return Seen(
            slices=tuple(
                SliceSeen(each.split_value, each.starts_at, each.ends_at, each.last_read_at) for each in slices
            )
            + self._never_read(dataset_id, split_value),
            dataset_last_read_at=self.progress.get(dataset_id),
            events=self._events_seen(dataset_id, key),
            deliveries_open=self._open(waited, slices),
            last_version_read_at=max(
                (
                    each.last_version_read_at
                    for each in slices
                    if each.starts_at is not None and each.last_version_read_at
                ),
                default=None,
            ),
            closed_through=self.closures.get(dataset_id),
        )

    def _never_read(self, dataset_id: UUID, split_value: str) -> tuple[SliceSeen, ...]:
        """The dataset's table rows with no slice yet, as slices never read: those of the split value (#37 review F5).

        A row of a table split by another field than the flow's may hold any split value, so it counts for each.
        """
        row_field, names = self.unread_rows.get(dataset_id, ("", []))
        return tuple(
            SliceSeen(split_value, None, None, None)
            for name in names
            if row_field != self.flow.split or name == split_value
        )

    def _events_seen(self, dataset_id: UUID, key: Key) -> EventsSeen:
        """The dataset's events of the period and split value, and when its latest event was stored."""
        found = self.events.get((dataset_id, *key))
        last = self.last_events.get(dataset_id)
        if found is None:
            return EventsSeen(last_stored_at=last)
        return EventsSeen(found.count, found.open, last, found.last_sealed_read_at)

    def _open(self, waited: Waited, slices: list[_Slice]) -> bool:
        """Whether the waited dataset is not yet delivered through its route: a delivery of those slices is open.

        A route not in the code, carrying another dataset, or switched off (it makes no delivery) never
        delivers it: it stays open (review D15, #37 review C8).
        """
        if waited.route is None:
            return False
        route = self.routes.get(waited.route)
        if route is None or route.dataset != waited.name or not route.is_on:
            return True
        return any((route.id, each.id) in self.open_deliveries for each in slices)


def _waited(flow: WaitingFlow, datasets: Mapping[str, _Dataset]) -> Iterator[Waited]:
    """Each dataset the flow waits for, with its settings in force; one not in the catalog read whole, never read."""
    for name, route in flow.waits_for:
        found = datasets.get(name)
        if found is None:
            yield Waited(name, "full", route)
            continue
        yield Waited(
            name,
            _CHANGE_KINDS.get(found.change or "", "full"),
            route,
            look_back=length_of(found.setting("look-back")),
            interval=length_of(found.setting("readiness-interval")),
            late_data=found.setting("late-data"),
            read_per_slice=found.read_per_slice,
        )


def _in_table(each: _Slice, dataset: _Dataset) -> bool:
    """Whether a slice is still read: any slice of a dataset not read from a table; else one of a row still in it."""
    return dataset.row_field is None or str(each.values.get(dataset.row_field)) in dataset.row_names


def read_facts(tx: Transaction, flow: WaitingFlow, now: datetime) -> FlowFacts:
    """What the hub recorded for `flow`'s check, read in its tenant's transaction `tx`, as of `now`."""
    names = [name for name, _ in flow.waits_for]
    datasets = {each.name: each for each in tx.fetch_all(_Dataset, _DATASETS, {"names": names})}
    ids = [each.id for each in datasets.values()]
    routes = [route for _, route in flow.waits_for if route is not None]
    found_routes = {each.name: each for each in tx.fetch_all(_Route, _ROUTES, {"names": routes})}
    split = flow.split or ""
    by_period = {"length": flow.length, "time_zone": flow.time_zone, "split": split, "ids": ids}
    # In this order: a seal moves a slice's last read, or an event to done, or the dataset's closure,
    # and makes the route's delivery in one commit, so the deliveries are read after what says data
    # is in (review D16).
    by_id = {each.id: each for each in datasets.values()}
    # the closures first: a seal that closes the dataset has sealed its slices and events, so these, read
    # after, are never older than the closure (webhooks review 3)
    closures = {each.dataset_id: each.closed_through for each in tx.fetch_all(_Closure, _CLOSURES, {"ids": ids})}
    # a row taken out of its table is read no more, so never waited for (#37 review C10)
    slices = [
        each
        for each in tx.fetch_all(_Slice, _SLICES, {"split": split, "ids": ids})
        if _in_table(each, by_id[each.dataset_id])
    ]
    progress = {each.dataset_id: each.last_read_at for each in tx.fetch_all(_Progress, _PROGRESS, {"ids": ids})}
    events = {
        (each.dataset_id, each.starts_at, each.split_value): each for each in tx.fetch_all(_Events, _EVENTS, by_period)
    }
    last_events = {
        each.dataset_id: each.last_stored_at for each in tx.fetch_all(_LastEvent, _LAST_EVENTS, {"ids": ids})
    }
    route_ids = [each.id for each in found_routes.values()]
    open_deliveries = {
        (each.route_id, each.partition_id) for each in tx.fetch_all(_Open, _OPEN_DELIVERIES, {"routes": route_ids})
    }
    read_rows = {(each.dataset_id, str(each.values.get(by_id[each.dataset_id].row_field or ""))) for each in slices}
    unread_rows = {
        each.id: (each.row_field, [name for name in each.row_names if (each.id, name) not in read_rows])
        for each in datasets.values()
        if each.row_field is not None
    }
    facts = FlowFacts(
        flow=flow,
        now=now,
        waited=list(_waited(flow, datasets)),
        ids={name: each.id for name, each in datasets.items()},
        routes=found_routes,
        slices=slices,
        progress=progress,
        open_deliveries=open_deliveries,
        events=events,
        last_events=last_events,
        unread_rows=unread_rows,
        closures=closures,
    )
    starts = sorted({start for start, _ in facts.periods_to_check()})
    rows = tx.fetch_all(PeriodRow, _PERIODS, {"flow_id": flow.flow_id, "starts": starts})
    facts.rows = {(row.starts_at, row.split_value): row for row in rows}
    last = tx.fetch_one(_LastFiring, _LAST_FIRING, {"flow_id": flow.flow_id})
    facts.last_fired_at = None if last is None else last.fired_at
    return facts
