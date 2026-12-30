"""One run whole, as `fcon dev` waits for it and shows it (dev-loop, design decision 3).

The run, what its reads found, and for each route of its flow the deliveries of the versions it read,
with the records set aside and the changes waiting for approval on them, at most `MOST_LISTED` of
each with how many there are, the deliveries a person must see to first. A delivery is the run's when a read task of the run read its version;
so is one of a slice a record of that version moved out of. A record's values are never shown.

`is_over` says nothing of the run moves by itself any more: the run has ended, and each of its
deliveries is done, failed or held, or waits behind one of its slice that failed or is held.
"""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import LiteralString
from uuid import UUID

from fcon_server.dashboard.runs import RunDetail, TaskRow, run_detail
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Action, Caller, require

MOST_LISTED = 50  # deliveries, set-aside records and holds a route lists; the counts are of all
_STILL_MOVING = frozenset({"waiting", "applying", "reversing"})
_NEED_A_PERSON = frozenset({"failed", "held"})


@dataclass(frozen=True)
class RunCounts:
    """What the run's reads found: read, added, changed, unchanged, deleted, set aside, and held for approval."""

    read: int = 0
    added: int = 0
    changed: int = 0
    unchanged: int = 0
    deleted: int = 0
    set_aside: int = 0
    held: int = 0


@dataclass(frozen=True)
class FailedWork:
    """A plan, read or seal task of the run that failed, and its last error."""

    id: UUID
    kind: str
    error: str | None


@dataclass(frozen=True)
class DeliveryResult:
    """A delivery of the run: its state and why, its last error, and whether it waits behind one that failed or is held."""

    id: UUID
    state: str
    reason: str | None
    error: str | None
    is_stuck: bool

    @property
    def is_moving(self) -> bool:
        """Whether it can still change without a person."""
        return self.state in _STILL_MOVING and not self.is_stuck

    @property
    def needs_a_person(self) -> bool:
        """Whether it failed, is held, or waits behind one that did."""
        return self.state in _NEED_A_PERSON or self.is_stuck


@dataclass(frozen=True)
class SetAsideResult:
    """A record of the run set aside: its key and why."""

    key: str
    reason: str


@dataclass(frozen=True)
class HoldResult:
    """A change of the run waiting for approval: its record's key, what would be done, and the rule that holds it, if one."""

    key: str
    op: str | None
    rule: str | None


@dataclass(frozen=True)
class RouteResult:
    """What a route of the flow did with the run: records received, its deliveries, set-aside records and holds.

    The lists hold at most `MOST_LISTED` each; the `_count`s are of all.
    """

    name: str
    received: int = 0
    deliveries: tuple[DeliveryResult, ...] = ()
    delivery_count: int = 0
    set_aside: tuple[SetAsideResult, ...] = ()
    set_aside_count: int = 0
    holds: tuple[HoldResult, ...] = ()
    hold_count: int = 0


@dataclass(frozen=True)
class RunResult:
    """A run whole: its flow, state and version, what it read, the work that failed, its routes, and whether it is over."""

    id: UUID
    flow: str
    state: str
    code_version: str | None
    started_at: datetime
    is_over: bool
    counts: RunCounts
    failed: tuple[FailedWork, ...] = ()
    set_aside_at_read: tuple[SetAsideResult, ...] = ()
    routes: tuple[RouteResult, ...] = field(default=())


@dataclass(frozen=True)
class _Name:
    """A route's full name."""

    name: str


@dataclass(frozen=True)
class _Versions:
    """What the versions the run's reads made hold, added up."""

    added: int
    changed: int
    deleted: int


@dataclass(frozen=True)
class _Delivery:
    """A delivery of the run as the query reads it."""

    route: str
    id: UUID
    state: str
    reason: str | None
    error: str | None
    is_stuck: bool
    applied: int
    changes: int


@dataclass(frozen=True)
class _SetAside:
    """A record set aside on a route, or as it was read (no route), and how many the route has."""

    route: str | None
    key: str
    reason: str
    total: int


@dataclass(frozen=True)
class _Hold:
    """A change waiting for approval on a route, and how many the route has."""

    route: str
    key: str
    op: str | None
    rule: str | None
    total: int


# The flow's routes as its code declares them now.
_ROUTES = """
    SELECT e.name FROM fcon.catalog_entry e
    JOIN fcon.catalog_definition d
        ON d.tenant_id = %(tenant_id)s AND d.package_version_id = e.package_version_id AND d.entry_id = e.id
    WHERE e.tenant_id = %(tenant_id)s AND e.kind = 'route' AND e.is_in_code AND d.definition ->> 'flow' = %(flow)s
    ORDER BY e.name COLLATE "und-x-icu"
"""
# The versions the run's read tasks made, and their deliveries on the flow's routes: each version's own,
# and those of the slices its records moved out of, made at its commit.
_OF_RUN: LiteralString = """
    WITH read_version AS (
        SELECT v.id, v.dataset_id, v.commit_number, v.added, v.changed, v.deleted FROM fcon.task t
        JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.read_id = t.id AND v.commit_number IS NOT NULL
        WHERE t.tenant_id = %(tenant_id)s AND t.run_id = %(run_id)s AND t.kind = 'read'
    ), run_delivery AS (
        SELECT d.*, route.name AS route, v.added + v.changed + v.deleted AS changes FROM fcon.delivery d
        JOIN read_version v ON v.dataset_id = d.dataset_id AND v.commit_number = d.commit_number
            AND (d.version_id = v.id OR (d.version_id IS NULL AND d.kind = 'moved_out'))
        JOIN fcon.catalog_entry route ON route.tenant_id = %(tenant_id)s AND route.id = d.route_id
        WHERE d.tenant_id = %(tenant_id)s AND route.name = ANY(%(routes)s)
    )
"""
_READ_VERSIONS: LiteralString = """
    SELECT coalesce(sum(added), 0)::bigint AS added, coalesce(sum(changed), 0)::bigint AS changed,
        coalesce(sum(deleted), 0)::bigint AS deleted
    FROM read_version
"""
_VERSIONS = _OF_RUN + _READ_VERSIONS
_READ_DELIVERIES: LiteralString = """
    SELECT DISTINCT ON (d.created_at, d.id) d.route, d.id, d.state, d.applied, d.changes,
        CASE WHEN d.state = 'held' THEN coalesce(d.verdict ->> 'why', d.reason) ELSE d.reason END AS reason,
        (SELECT a.error_message FROM fcon.delivery_attempt a WHERE a.tenant_id = %(tenant_id)s AND a.delivery_id = d.id
            ORDER BY a.number DESC LIMIT 1) AS error,
        d.state = 'waiting' AND EXISTS (
            SELECT FROM fcon.delivery ahead
            WHERE ahead.tenant_id = %(tenant_id)s AND ahead.route_id = d.route_id AND ahead.partition_id = d.partition_id
                AND (ahead.commit_number, ahead.id) < (d.commit_number, d.id) AND ahead.state IN ('failed', 'held')
        ) AS is_stuck
    FROM run_delivery d ORDER BY d.created_at, d.id
"""
_DELIVERIES = _OF_RUN + _READ_DELIVERIES
_READ_SET_ASIDE: LiteralString = """
    SELECT route, key, reason, total FROM (
        SELECT found.*, count(*) OVER (PARTITION BY route) AS total,
            row_number() OVER (PARTITION BY route ORDER BY key, id) AS place
        FROM (
            SELECT s.id, d.route, s.key, s.reason FROM fcon.set_aside_record s
            JOIN (SELECT DISTINCT id, route FROM run_delivery) d ON d.id = s.delivery_id
            WHERE s.tenant_id = %(tenant_id)s AND s.state = 'open'
            UNION ALL
            SELECT s.id, NULL, s.key, s.reason FROM fcon.set_aside_record s
            JOIN read_version v ON v.id = s.version_id
            WHERE s.tenant_id = %(tenant_id)s AND s.route_id IS NULL AND s.state = 'open'
        ) AS found
    ) AS placed WHERE place <= %(most)s ORDER BY route, place
"""
_SET_ASIDE = _OF_RUN + _READ_SET_ASIDE
_READ_HOLDS: LiteralString = """
    SELECT route, key, op, rule, total FROM (
        SELECT d.route, w.key, w.change_kind AS op, w.rule, count(*) OVER (PARTITION BY d.route) AS total,
            row_number() OVER (PARTITION BY d.route ORDER BY w.key, w.id) AS place
        FROM fcon.waiting_record w
        JOIN (SELECT DISTINCT id, route FROM run_delivery) d ON d.id = w.delivery_id
        WHERE w.tenant_id = %(tenant_id)s AND w.state = 'waiting' AND w.waits_for = 'approval'
    ) AS placed WHERE place <= %(most)s ORDER BY route, place
"""
_HOLDS = _OF_RUN + _READ_HOLDS


def _by_route[T: (_Delivery, _SetAside, _Hold)](rows: Iterable[T]) -> dict[str | None, list[T]]:
    """The rows by their route, in the order read."""
    found: defaultdict[str | None, list[T]] = defaultdict(list)
    for row in rows:
        found[row.route].append(row)
    return found


def _total(rows: Sequence[_SetAside | _Hold]) -> int:
    """How many there are in all, as every row listed says."""
    return rows[0].total if rows else 0


def _delivery(row: _Delivery) -> DeliveryResult:
    """The delivery as it is shown."""
    return DeliveryResult(row.id, row.state, row.reason, row.error, row.is_stuck)


def _route(name: str, made: list[_Delivery], aside: list[_SetAside], held: list[_Hold]) -> RouteResult:
    """What the route did with the run."""
    deliveries = sorted(map(_delivery, made), key=lambda each: not each.needs_a_person)
    return RouteResult(
        name,
        received=sum(row.applied for row in made),
        deliveries=tuple(deliveries[:MOST_LISTED]),
        delivery_count=len(made),
        set_aside=tuple(SetAsideResult(row.key, row.reason) for row in aside),
        set_aside_count=_total(aside),
        holds=tuple(HoldResult(row.key, row.op, row.rule) for row in held),
        hold_count=_total(held),
    )


def _tasks(detail: RunDetail) -> list[TaskRow]:
    """The run's own tasks."""
    return [task for group in detail.groups for task in group.tasks]


@dataclass(frozen=True)
class _Read:
    """How many records the run's read tasks read and found unchanged."""

    read: int
    unchanged: int


_READ = """
    SELECT coalesce(sum(records_read), 0)::bigint AS read, coalesce(sum(records_unchanged), 0)::bigint AS unchanged
    FROM fcon.task WHERE tenant_id = %(tenant_id)s AND run_id = %(run_id)s AND kind = 'read'
"""


def run_result(store: Store, caller: Caller, run_id: UUID) -> RunResult:
    """The run `run_id` whole; for an operator, as it shows deliveries and what is set aside.

    Raises `NotAllowedError` below an operator, and `NotFoundError` when the caller's tenant has no such run.
    """
    require(store, caller, Action.SEE_DELIVERIES)
    detail = run_detail(store, caller, run_id)
    run = detail.run
    with store.transaction(caller.context) as tx:
        names = [row.name for row in tx.fetch_all(_Name, _ROUTES, {"flow": run.flow})]
        params: dict[str, object] = {"run_id": run_id, "routes": names, "most": MOST_LISTED}
        [read] = tx.fetch_all(_Read, _READ, {"run_id": run_id})
        [versions] = tx.fetch_all(_Versions, _VERSIONS, params)
        deliveries = tx.fetch_all(_Delivery, _DELIVERIES, params)
        aside = _by_route(tx.fetch_all(_SetAside, _SET_ASIDE, params))
        held = _by_route(tx.fetch_all(_Hold, _HOLDS, params))
    made = _by_route(deliveries)
    routes = tuple(_route(name, made[name], aside[name], held[name]) for name in names)
    at_read = aside[None]
    whole = sum(row.changes for row in deliveries if row.state == "held")
    counts = RunCounts(
        read=read.read,
        added=versions.added,
        changed=versions.changed,
        unchanged=read.unchanged,
        deleted=versions.deleted,
        set_aside=_total(at_read) + sum(route.set_aside_count for route in routes),
        held=whole + sum(route.hold_count for route in routes),
    )
    moving = any(_delivery(row).is_moving for row in deliveries)
    return RunResult(
        run.id,
        run.flow,
        run.state,
        run.code_version,
        run.started_at,
        is_over=run.has_ended and not moving,
        counts=counts,
        failed=tuple(FailedWork(t.id, t.kind, t.error) for t in _tasks(detail) if t.state == "failed"),
        set_aside_at_read=tuple(SetAsideResult(row.key, row.reason) for row in at_read),
        routes=routes,
    )
