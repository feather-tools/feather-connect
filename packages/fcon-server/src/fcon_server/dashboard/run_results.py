"""One run whole, as `fcon dev` waits for it and shows it (dev-loop, design decision 3).

The run, what its reads found, and for each route its flow had in the run's code version the deliveries of the versions it read,
with the records set aside and the changes waiting for approval on them, at most `MOST_LISTED` of
each with how many there are, the deliveries a person must see to first. A delivery is the run's when a read task of the run read its version;
so is one of a slice a record of that version moved out of, and one that sends a record of it that waited. A record
set aside as it was read is the run's when it was set aside on a dataset the run read, between the run's start and end.
A record's values are never shown.

A route also shows what else its destination lacks, whichever run it is from: its `others`, the
deliveries not finished beside the run's and those that gave it its whole state when the run's code
version was switched on; and every record set aside or waiting on it, each marked when it is the run's.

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
_UNFINISHED = frozenset({"queued", "claimed", "waiting"})  # a task's states before it ends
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
    """A plan, read or seal task of the run that failed, or that is being tried again, and its last error."""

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
    is_moving: bool  # it can still change without a person
    received: int

    @property
    def needs_a_person(self) -> bool:
        """Whether it failed, is held, or waits behind one that did."""
        return self.state in _NEED_A_PERSON or self.is_stuck


@dataclass(frozen=True)
class SetAsideResult:
    """A record set aside: its key, why, and whether a delivery or read of the run set it aside."""

    id: UUID
    key: str
    reason: str
    is_of_run: bool


@dataclass(frozen=True)
class HoldResult:
    """A change that waits, the run's or an earlier one's: its record's key, what would be done, what it waits for, and the rule that holds it.

    `waits_for` is "approval", "earlier" (an earlier change of the record waits) or "parent" (its parent's record).
    """

    id: UUID
    key: str
    op: str | None
    rule: str | None
    waits_for: str
    is_of_run: bool


@dataclass(frozen=True)
class RouteResult:
    """What a route of the flow did with the run: records received, its deliveries, set-aside records and holds; and its others.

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
    others: tuple[DeliveryResult, ...] = ()
    other_count: int = 0
    is_others_moving: bool = False  # whether one of its others, listed or not, can still change without a person
    first_received: int = 0  # by a route new in the run's code version, of its whole state


@dataclass(frozen=True)
class RunResult:
    """A run whole: its flow, state and version, what it read, its failed work and what is tried again, its routes, and whether it is over."""

    id: UUID
    flow: str
    state: str
    code_version: str | None
    started_at: datetime
    is_over: bool
    counts: RunCounts
    failed: tuple[FailedWork, ...] = ()
    tried_again: tuple[FailedWork, ...] = ()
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
    """A delivery as the queries read it: the changes of the run's version it holds, and how many the query found on its route."""

    route: str
    id: UUID
    state: str
    reason: str | None
    error: str | None
    is_stuck: bool
    applied: int
    changes: int
    total: int
    first_received: int
    others_moving: bool  # of a route's others: whether one, listed or not, can still change without a person


@dataclass(frozen=True)
class _SetAside:
    """A record set aside on a route, or as it was read (no route), and how many the route has, in all and of the run."""

    route: str | None
    id: UUID
    key: str
    reason: str
    is_of_run: bool
    total: int
    total_of_run: int


@dataclass(frozen=True)
class _Hold:
    """A change that waits on a route, and how many the route has and how many of them wait for approval."""

    route: str
    id: UUID
    key: str
    op: str | None
    rule: str | None
    waits_for: str
    is_of_run: bool
    total: int
    for_approval: int  # of the run's own


# The flow's routes as the run's code version declares them, so a later switch hides none of its
# deliveries; as the code declares them now for a run with no version yet.
_ROUTES = """
    SELECT e.name FROM fcon.catalog_entry e
    JOIN fcon.catalog_definition d ON d.tenant_id = %(tenant_id)s AND d.entry_id = e.id
    JOIN fcon.package_version v ON v.tenant_id = %(tenant_id)s AND v.id = d.package_version_id
    WHERE e.tenant_id = %(tenant_id)s AND e.kind = 'route' AND d.definition ->> 'flow' = %(flow)s
        AND CASE WHEN %(code_version)s::text IS NULL THEN e.is_in_code AND d.package_version_id = e.package_version_id
            ELSE v.package = e.package AND v.version = %(code_version)s END
    ORDER BY e.name COLLATE "und-x-icu"
"""
# The versions the run's read tasks made, and their deliveries on the flow's routes: each version's own,
# those of the slices its records moved out of, made at its commit, and those that send, later, a record
# that waited in one of them.
_OF_RUN: LiteralString = """
    WITH read_version AS (
        SELECT v.id, v.dataset_id, v.commit_number, v.added, v.changed, v.deleted FROM fcon.task t
        JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.read_id = t.id AND v.commit_number IS NOT NULL
        WHERE t.tenant_id = %(tenant_id)s AND t.run_id = %(run_id)s AND t.kind = 'read'
    ), read_delivery AS (
        SELECT d.*, route.name AS route, v.added + v.changed + v.deleted AS changes FROM fcon.delivery d
        JOIN read_version v ON v.dataset_id = d.dataset_id AND v.commit_number = d.commit_number
            AND (d.version_id = v.id OR (d.version_id IS NULL AND d.kind = 'moved_out'))
        JOIN fcon.catalog_entry route ON route.tenant_id = %(tenant_id)s AND route.id = d.route_id
        WHERE d.tenant_id = %(tenant_id)s AND route.name = ANY(%(routes)s)
    ), run_delivery AS (
        SELECT * FROM read_delivery
        UNION ALL
        SELECT d.*, sent.route, 0 AS changes FROM (
            SELECT DISTINCT w.released_delivery_id AS id, waited.route FROM fcon.waiting_record w
            JOIN read_delivery waited ON waited.id = coalesce(w.origin_delivery_id, w.delivery_id)
            WHERE w.tenant_id = %(tenant_id)s
        ) sent JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = sent.id
    )
"""
_READ_VERSIONS: LiteralString = """
    SELECT coalesce(sum(added), 0)::bigint AS added, coalesce(sum(changed), 0)::bigint AS changed,
        coalesce(sum(deleted), 0)::bigint AS deleted
    FROM read_version
"""
_VERSIONS = _OF_RUN + _READ_VERSIONS
# What is read of a delivery `d`: why it is in its state, its last error, and whether it is stuck.
_SHOWN: LiteralString = """
        d.route, d.id, d.state, d.applied, d.changes,
        CASE WHEN d.state = 'held' THEN coalesce(d.verdict ->> 'why', d.reason) ELSE d.reason END AS reason,
        (SELECT a.error_message FROM fcon.delivery_attempt a WHERE a.tenant_id = %(tenant_id)s AND a.delivery_id = d.id
            ORDER BY a.number DESC LIMIT 1) AS error,
        d.state = 'waiting' AND EXISTS (
            SELECT FROM fcon.delivery ahead
            WHERE ahead.tenant_id = %(tenant_id)s AND ahead.route_id = d.route_id AND ahead.partition_id = d.partition_id
                AND (ahead.commit_number, ahead.id) < (d.commit_number, d.id) AND ahead.state IN ('failed', 'held')
        ) AS is_stuck
"""
_PICK_DELIVERIES: LiteralString = (
    "SELECT DISTINCT ON (d.created_at, d.id) 0 AS total, 0 AS first_received, false AS others_moving,"
)
_DELIVERIES = _OF_RUN + _PICK_DELIVERIES + _SHOWN + " FROM run_delivery d ORDER BY d.created_at, d.id"
# The routes' other deliveries, those a person must see to first (module docstring).
_OTHER_DELIVERY: LiteralString = """
    , flow_route AS (
        SELECT id, name FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND name = ANY(%(routes)s)
    ), other AS (
        SELECT d.* FROM fcon.delivery d
        WHERE d.tenant_id = %(tenant_id)s AND d.route_id IN (SELECT id FROM flow_route)
            AND d.state IN ('waiting', 'applying', 'reversing', 'failed', 'held')
        UNION ALL
        SELECT d.* FROM fcon.delivery d
        WHERE d.tenant_id = %(tenant_id)s AND d.route_id IN (SELECT id FROM flow_route)
            AND d.kind = 'starting' AND d.state = 'applied' AND d.package_version_id IN (
                SELECT id FROM fcon.package_version WHERE tenant_id = %(tenant_id)s AND version = %(code_version)s
            )
    ), placed AS (
        SELECT d.*, route.name AS route, 0 AS changes, count(*) OVER (PARTITION BY d.route_id) AS total,
            coalesce(sum(d.applied) FILTER (WHERE d.state = 'applied') OVER (PARTITION BY d.route_id), 0)::bigint
                AS first_received,
            bool_or(d.state IN ('applying', 'reversing') OR d.state = 'waiting' AND NOT EXISTS (
                SELECT FROM fcon.delivery ahead
                WHERE ahead.tenant_id = %(tenant_id)s AND ahead.route_id = d.route_id
                    AND ahead.partition_id = d.partition_id AND (ahead.commit_number, ahead.id) < (d.commit_number, d.id)
                    AND ahead.state IN ('failed', 'held')
            )) OVER (PARTITION BY d.route_id) AS others_moving,
            row_number() OVER (PARTITION BY d.route_id
                ORDER BY d.state NOT IN ('failed', 'held'), d.state = 'applied', d.created_at, d.id) AS place
        FROM other d JOIN flow_route route ON route.id = d.route_id
        WHERE NOT EXISTS (SELECT FROM run_delivery mine WHERE mine.id = d.id)
    )
    SELECT d.total, d.first_received, d.others_moving,"""
_OTHERS = _OF_RUN + _OTHER_DELIVERY + _SHOWN + " FROM placed d WHERE d.place <= %(most)s ORDER BY d.route, d.place"
_READ_SET_ASIDE: LiteralString = """
    SELECT route, id, key, reason, is_of_run, total, total_of_run FROM (
        SELECT found.*, count(*) OVER (PARTITION BY route) AS total,
            count(*) FILTER (WHERE is_of_run) OVER (PARTITION BY route) AS total_of_run,
            row_number() OVER (PARTITION BY route ORDER BY is_of_run DESC, key, id) AS place
        FROM (
            SELECT s.id, route.name AS route, s.key, s.reason,
                EXISTS (SELECT FROM run_delivery d WHERE d.id = s.delivery_id) AS is_of_run
            FROM fcon.set_aside_record s
            JOIN fcon.catalog_entry route ON route.tenant_id = %(tenant_id)s AND route.id = s.route_id
            WHERE s.tenant_id = %(tenant_id)s AND s.state = 'open' AND route.name = ANY(%(routes)s)
            UNION ALL
            SELECT s.id, NULL, s.key, s.reason, true FROM fcon.set_aside_record s
            WHERE s.tenant_id = %(tenant_id)s AND s.route_id IS NULL AND s.state = 'open'
                AND s.created_at >= %(started_at)s AND (%(ended_at)s::timestamptz IS NULL OR s.created_at <= %(ended_at)s)
                AND s.dataset_id IN (
                    SELECT p.dataset_id FROM fcon.task t
                    JOIN fcon.partition p ON p.tenant_id = %(tenant_id)s AND p.id = t.partition_id
                    WHERE t.tenant_id = %(tenant_id)s AND t.run_id = %(run_id)s AND t.kind = 'read'
                )
        ) AS found
    ) AS placed WHERE place <= %(most)s ORDER BY route, place
"""
_SET_ASIDE = _OF_RUN + _READ_SET_ASIDE
_READ_HOLDS: LiteralString = """
    SELECT route, id, key, op, rule, waits_for, is_of_run, total, for_approval FROM (
        SELECT found.*, count(*) OVER (PARTITION BY route) AS total,
            count(*) FILTER (WHERE is_of_run AND waits_for = 'approval') OVER (PARTITION BY route) AS for_approval,
            row_number() OVER (PARTITION BY route ORDER BY is_of_run DESC, key, id) AS place
        FROM (
            SELECT w.id, route.name AS route, w.key, w.change_kind AS op, w.rule, w.waits_for,
                EXISTS (SELECT FROM run_delivery d WHERE d.id = w.delivery_id) AS is_of_run
            FROM fcon.waiting_record w
            JOIN fcon.catalog_entry route ON route.tenant_id = %(tenant_id)s AND route.id = w.route_id
            WHERE w.tenant_id = %(tenant_id)s AND w.state = 'waiting' AND route.name = ANY(%(routes)s)
        ) AS found
    ) AS placed WHERE place <= %(most)s ORDER BY route, place
"""
_HOLDS = _OF_RUN + _READ_HOLDS


def _by_route[T: (_Delivery, _SetAside, _Hold)](rows: Iterable[T]) -> dict[str | None, list[T]]:
    """The rows by their route, in the order read."""
    found: defaultdict[str | None, list[T]] = defaultdict(list)
    for row in rows:
        found[row.route].append(row)
    return found


def _total(rows: Sequence[_SetAside | _Hold | _Delivery]) -> int:
    """How many there are in all, as every row listed says."""
    return rows[0].total if rows else 0


def _delivery(row: _Delivery) -> DeliveryResult:
    """The delivery as it is shown."""
    is_moving = row.state in _STILL_MOVING and not row.is_stuck
    return DeliveryResult(row.id, row.state, row.reason, row.error, row.is_stuck, is_moving, row.applied)


def _aside(row: _SetAside) -> SetAsideResult:
    """The record set aside as it is shown."""
    return SetAsideResult(row.id, row.key, row.reason, row.is_of_run)


def _route(
    name: str, made: list[_Delivery], aside: list[_SetAside], held: list[_Hold], others: list[_Delivery]
) -> RouteResult:
    """What the route did with the run."""
    deliveries = sorted(map(_delivery, made), key=lambda each: not each.needs_a_person)
    return RouteResult(
        name,
        received=sum(row.applied for row in made),
        deliveries=tuple(deliveries[:MOST_LISTED]),
        delivery_count=len(made),
        set_aside=tuple(map(_aside, aside)),
        set_aside_count=_total(aside),
        holds=tuple(HoldResult(row.id, row.key, row.op, row.rule, row.waits_for, row.is_of_run) for row in held),
        hold_count=_total(held),
        others=tuple(map(_delivery, others)),
        other_count=_total(others),
        is_others_moving=others[0].others_moving if others else False,
        first_received=others[0].first_received if others else 0,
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
        names = [row.name for row in tx.fetch_all(_Name, _ROUTES, {"flow": run.flow, "code_version": run.code_version})]
        params: dict[str, object] = {
            "run_id": run_id,
            "started_at": run.started_at,
            "ended_at": run.updated_at if run.has_ended else None,
            "code_version": run.code_version,
            "routes": names,
            "most": MOST_LISTED,
        }
        [read] = tx.fetch_all(_Read, _READ, {"run_id": run_id})
        [versions] = tx.fetch_all(_Versions, _VERSIONS, params)
        deliveries = tx.fetch_all(_Delivery, _DELIVERIES, params)
        others = _by_route(tx.fetch_all(_Delivery, _OTHERS, params))
        aside = _by_route(tx.fetch_all(_SetAside, _SET_ASIDE, params))
        held = _by_route(tx.fetch_all(_Hold, _HOLDS, params))
    tasks = _tasks(detail)
    made = _by_route(deliveries)
    routes = tuple(_route(name, made[name], aside[name], held[name], others[name]) for name in names)
    at_read = aside[None]
    whole = sum(row.changes for row in deliveries if row.state == "held")
    counts = RunCounts(
        read=read.read,
        added=versions.added,
        changed=versions.changed,
        unchanged=read.unchanged,
        deleted=versions.deleted,
        set_aside=sum(rows[0].total_of_run for rows in aside.values() if rows),
        held=whole + sum(rows[0].for_approval for rows in held.values() if rows),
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
        failed=tuple(FailedWork(t.id, t.kind, t.error) for t in tasks if t.state == "failed"),
        tried_again=tuple(FailedWork(t.id, t.kind, t.error) for t in tasks if t.error and t.state in _UNFINISHED),
        set_aside_at_read=tuple(map(_aside, at_read)),
        routes=routes,
    )
