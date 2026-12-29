"""Order: per route and slice, by commit number, ties by id, one writer at a time (design decision 3).

`lock_slices` takes the transaction lock of each route and slice, sorted, in a lock class of its
own; a seal takes them after its progress row, and `start` before it reads a slice's deliveries.
`start` lets a delivery go when every earlier one of its route and slice is done for ordering
(`fcon_sdk.core.order`) and none other is applying; it opens a `running` attempt holding a lease
on the database's clock (ADR 0029), refuses while another attempt's lease is live, and ends one
whose lease passed as `crashed` (the design's adversarial review, point 2).

On a route of a dataset whose split can move a record between slices (by a value, a day, a month:
`moves_records`), deliveries apply in one slice at a time (several-triggers, design decision 5; ADR
0061 point 4): a delivery does not start while one of another slice is applying or reversing, so an
older copy of a record is never in flight beside a newer one, whatever made it (a move, a replay, a
resend, a restart, a supersede, a skip); the destination's check (`sending.block_changes`) then
refuses an older copy once a newer one is recorded. So that a busy slice can't keep another
waiting, the earliest delivery by commit that could start in its own slice goes first. The whole
rule is checked at every start and resume, in one query (`_BLOCKER`, whose comment states it). Such a
start takes the route's lock (`lock_route_of`) before its slice's, so two never start side by
side unseen by each other. A route of a dataset split by key hash, or not split, keeps its slices
side by side: a record never changes slice there.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from fcon_sdk.core.order import DONE_FOR_ORDERING
from fcon_server.catalog.known_settings import NONE
from fcon_server.delivery import ledger
from fcon_server.delivery.ledger import Delivery, StateMoveError
from fcon_server.delivery.routes import moves_records, route
from fcon_server.delivery.slices import state_of
from fcon_server.store.tables import DELIVERY_ATTEMPT
from fcon_server.store.transaction import Transaction

ORDER_LOCK_CLASS = 36  # the advisory lock class of route-and-slice locks (issue 36); sealing's is 35
LEASE = timedelta(seconds=30)  # an attempt's lease, renewed with each block, as the engine's claims' (#42)
_LOCK = """
    SELECT pg_advisory_xact_lock(%(lock_class)s,
        hashtext(%(tenant_id)s || ':' || %(route_id)s::text || ':' || %(partition_id)s::text))
"""


ROUTE_LOCK_CLASS = 207  # the advisory lock class of a route's starts, one slice applying at a time (issue 207)
_ROUTE_LOCK = "SELECT pg_advisory_xact_lock(%(lock_class)s, hashtext(%(tenant_id)s || ':' || %(route_id)s::text))"


def lock_route_of(tx: Transaction, delivery: Delivery) -> None:
    """Takes the lock of the route's starts until the transaction ends, where its slices apply one at a time.

    Every path that starts a delivery takes it before any route-and-slice lock (convention 13).
    """
    if moves_records(tx, delivery.dataset_id):
        tx.execute(_ROUTE_LOCK, {"lock_class": ROUTE_LOCK_CLASS, "route_id": delivery.route_id})


def lock_slices(tx: Transaction, slices: Iterable[tuple[UUID, UUID]]) -> None:
    """Takes the lock of each (route, slice) until the transaction ends, sorted, so two takers never deadlock.

    Two pairs whose keys share a 32-bit hash wait for each other, harmlessly.
    """
    for route_id, partition_id in sorted(set(slices)):
        tx.execute(_LOCK, {"lock_class": ORDER_LOCK_CLASS, "route_id": route_id, "partition_id": partition_id})


@dataclass(frozen=True)
class Started:
    """The delivery is applying (or reversing): its new attempt's number, and the block size kept from its first.

    `is_cut_to_fit` says this start fixed the block size below the route's `batch-size`, to the
    most its caller allowed. `cache` keeps what the attempt reads once, such as a state delivery's
    slice (`slices.state_of`).
    """

    delivery_id: UUID
    attempt: int
    block_size: int
    is_cut_to_fit: bool = False
    cache: dict[str, Any] = field(default_factory=dict[str, Any], compare=False, repr=False)


@dataclass(frozen=True)
class WaitingBehind:
    """The delivery waits behind the first of its route and slice not done for ordering, in that one's state.

    Where slices apply one at a time, it may be one of another slice: applying, or waiting with an earlier turn.
    """

    delivery_id: UUID
    state: str


@dataclass(frozen=True)
class Paused:
    """The delivery's route is paused until this time."""

    until: datetime


@dataclass(frozen=True)
class BeingDelivered:
    """Another attempt of the delivery holds a live lease: it is being delivered."""

    delivery_id: UUID
    attempt: int


@dataclass(frozen=True)
class _Blocker:
    """A delivery of the same route and slice that keeps another from starting."""

    id: UUID
    state: str


# The one rule of what a delivery waits behind, checked whenever it starts or resumes (`start`), so
# no request made earlier (a replay, a retry) can go round it. A delivery has *started* once it is
# applying or reversing, or waiting again after an attempt (a budget wait); it is *live* while an
# attempt of it holds an unexpired lease; it is *kept going* while it has an open deliver task.
# In its own slice it waits behind an earlier delivery not done for ordering, unless it has started
# (a release made since at an earlier commit waits for it instead), and behind another one applying
# or reversing. In its own slice, and in every slice where slices apply one at a time
# (`one_at_a_time`), it waits behind a later delivery that failed after an attempt: that one may have
# written with nothing recorded, so the check before sending could not leave the older copy out; the
# operator retries or skips it. Where slices apply one at a time it also waits behind a delivery of
# another slice that is kept going and (1) is live, whatever its commit: its block is at the
# destination now; or (2) has started and is later: it may have written with nothing recorded, so
# it finishes and records first, and the earlier one resuming after it has its copies of those
# records left out by the check before sending (the newest version wins); or (3) is waiting, earlier and first in its own slice, when
# this one has not started: the earliest that can goes first. One with no open task (its task
# failed) holds up only its own slice. No two wait for each other: a live one is running and waits
# for none, (2) points only from earlier to later, (3) only from a later one not started to an
# earlier one, and a started one never waits by (3) (convention 19).
_BLOCKER = """
    SELECT d.id, d.state FROM fcon.delivery AS d
    WHERE d.tenant_id = %(tenant_id)s AND d.route_id = %(route_id)s AND d.id <> %(id)s
        AND ((d.partition_id = %(partition_id)s AND (
                ((d.commit_number, d.id) < (%(commit_number)s, %(id)s) AND d.state <> ALL(%(done)s)
                    AND %(is_sending)s IS FALSE)
                OR d.state IN ('applying', 'reversing')))
            OR ((d.partition_id = %(partition_id)s OR %(one_at_a_time)s)
                AND (d.commit_number, d.id) > (%(commit_number)s, %(id)s) AND d.state = 'failed'
                AND EXISTS (
                    SELECT FROM fcon.delivery_attempt AS tried
                    WHERE tried.tenant_id = %(tenant_id)s AND tried.delivery_id = d.id))
            OR (%(one_at_a_time)s AND d.partition_id <> %(partition_id)s AND EXISTS (
                    SELECT FROM fcon.task AS task
                    WHERE task.tenant_id = %(tenant_id)s AND task.delivery_id = d.id
                        AND task.state IN ('queued', 'waiting', 'claimed'))
                AND (EXISTS (
                        SELECT FROM fcon.delivery_attempt AS live
                        WHERE live.tenant_id = %(tenant_id)s AND live.delivery_id = d.id AND live.state = 'running'
                            AND live.lease_ends_at > statement_timestamp())
                    OR (((d.commit_number, d.id) > (%(commit_number)s, %(id)s)
                            AND (d.state IN ('applying', 'reversing') OR (d.state = 'waiting' AND EXISTS (
                                SELECT FROM fcon.delivery_attempt AS tried
                                WHERE tried.tenant_id = %(tenant_id)s AND tried.delivery_id = d.id))))
                        OR (d.state = 'waiting' AND %(is_sending)s IS FALSE
                            AND (d.commit_number, d.id) < (%(commit_number)s, %(id)s)
                            AND NOT EXISTS (
                                SELECT FROM fcon.delivery AS ahead
                                WHERE ahead.tenant_id = %(tenant_id)s AND ahead.route_id = d.route_id
                                    AND ahead.partition_id = d.partition_id AND ahead.state <> ALL(%(done)s)
                                    AND (ahead.commit_number, ahead.id) < (d.commit_number, d.id)))))))
    ORDER BY d.commit_number, d.id LIMIT 1
"""
_TRIED = "SELECT EXISTS (SELECT FROM fcon.delivery_attempt WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s) AS tried"


@dataclass(frozen=True)
class _Tried:
    """Whether a delivery had an attempt."""

    tried: bool


@dataclass(frozen=True)
class _Attempt:
    """A running attempt of the delivery, and whether its lease is live on the database's clock."""

    id: UUID
    number: int
    is_live: bool
    row_version: int


_RUNNING = """
    SELECT id, number, coalesce(lease_ends_at > statement_timestamp(), false) AS is_live, row_version
    FROM fcon.delivery_attempt
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s AND state = 'running'
    ORDER BY number FOR UPDATE
"""


@dataclass(frozen=True)
class _Last:
    """The number of the delivery's last attempt, 0 before its first."""

    number: int


_LAST = """
    SELECT coalesce(max(number), 0) AS number FROM fcon.delivery_attempt
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s
"""
# Only the lease's end moves, from the database's clock (ADR 0029), as the engine's renewal does.
_LEASE = """
    UPDATE fcon.delivery_attempt SET lease_ends_at = statement_timestamp() + %(lease)s
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""


def is_being_delivered(tx: Transaction, delivery: Delivery) -> bool:
    """Whether another attempt of the held delivery holds a live lease; running attempts whose lease ran out end crashed.

    For a sender that ends a delivery without starting it (`recording.fail_unstarted`), as `start` would see it.
    """
    running = tx.fetch_all(_Attempt, _RUNNING, {"delivery_id": delivery.id})
    if any(attempt.is_live for attempt in running):
        return True
    for attempt in running:
        tx.update(DELIVERY_ATTEMPT, {"id": attempt.id}, {"state": "crashed", "ended_at": tx.now()}, attempt.row_version)
    return False


def start(
    tx: Transaction, delivery_id: UUID, lease: timedelta = LEASE, *, most_block_size: int | None = None
) -> Started | WaitingBehind | Paused | BeingDelivered:
    """Starts the delivery when its route and slice let it, inside the caller's transaction.

    A waiting delivery moves to applying; an applying one (cut short), or a reversing one, starts a
    new attempt. A state delivery's first attempt reads its slice once and keeps its block count, one at
    least on a route that replaces slices.
    The first attempt fixes the block size, the route's `batch-size`, or `most_block_size` when
    that is smaller (a budget's window, call-budgets design decision 9); later ones keep it, since
    a block's number is part of its changes' idempotency keys.
    Raises `StateMoveError` for a delivery in any other state, and `LookupError` when it or its
    route in the code is not there.
    """
    found = ledger.read(tx, delivery_id)
    lock_route_of(tx, found)
    lock_slices(tx, [(found.route_id, found.partition_id)])
    delivery = ledger.read(tx, delivery_id, held=True)
    if delivery.state not in {"waiting", "applying", "reversing"}:
        raise StateMoveError(f"a {delivery.state} delivery cannot start")
    settings = route(tx, delivery.route_id)
    paused_until = settings.setting("paused-until")
    if paused_until != NONE and datetime.fromisoformat(paused_until) > tx.now():
        return Paused(datetime.fromisoformat(paused_until))
    running = tx.fetch_all(_Attempt, _RUNNING, {"delivery_id": delivery.id})
    live = next((attempt for attempt in running if attempt.is_live), None)
    if live is not None:
        return BeingDelivered(delivery.id, live.number)
    blocker = waits_behind(tx, delivery)
    if blocker is not None:
        return blocker
    for attempt in running:
        tx.update(DELIVERY_ATTEMPT, {"id": attempt.id}, {"state": "crashed", "ended_at": tx.now()}, attempt.row_version)
    planned = int(settings.setting("batch-size"))
    fitted = planned if most_block_size is None else min(planned, most_block_size)
    is_cut_to_fit = delivery.block_size is None and fitted < planned
    block_size = delivery.block_size or fitted
    cache: dict[str, Any] = {}
    if delivery.state == "waiting":
        values: dict[str, object] = {"block_size": block_size}
        if delivery.content == "state" and delivery.block_count is None:
            blocks = -(-len(state_of(tx, delivery, cache)) // block_size)
            # A slice left with no records is replaced by an empty block, or nothing would remove what was there.
            values["block_count"] = max(blocks, 1) if settings.replaces_slices else blocks
        ledger.move(tx, delivery, "applying", values)
    return Started(delivery.id, _new_attempt(tx, delivery.id, lease), block_size, is_cut_to_fit, cache)


def waits_behind(tx: Transaction, delivery: Delivery) -> WaitingBehind | None:
    """What the delivery waits behind, as `start` judges it, taking no lock (a page shows it); None for nothing."""
    params = {
        "id": delivery.id,
        "route_id": delivery.route_id,
        "partition_id": delivery.partition_id,
        "commit_number": delivery.commit_number,
        "done": sorted(DONE_FOR_ORDERING),
        "is_sending": _has_started(tx, delivery),
        "one_at_a_time": moves_records(tx, delivery.dataset_id),
    }
    blocker = tx.fetch_one(_Blocker, _BLOCKER, params)
    return None if blocker is None else WaitingBehind(blocker.id, blocker.state)


def _has_started(tx: Transaction, delivery: Delivery) -> bool:
    """Whether the delivery has started: applying or reversing, or waiting again after an attempt (a budget wait)."""
    if delivery.state in {"applying", "reversing"}:
        return True
    if delivery.state != "waiting":
        return False
    found = tx.fetch_one(_Tried, _TRIED, {"id": delivery.id})
    return found is not None and found.tried


def _new_attempt(tx: Transaction, delivery_id: UUID, lease: timedelta) -> int:
    """Adds the delivery's next attempt, running, its lease ending `lease` from the database's now; gives its number."""
    last = tx.fetch_one(_Last, _LAST, {"delivery_id": delivery_id})
    if last is None:  # pragma: no cover - an aggregate always gives its one row
        raise LookupError(delivery_id)
    number = last.number + 1
    key = tx.insert(
        DELIVERY_ATTEMPT, {"delivery_id": delivery_id, "number": number, "state": "running", "started_at": tx.now()}
    )
    tx.execute(_LEASE, {"id": key["id"], "lease": lease})
    return number


@dataclass(frozen=True)
class _Id:
    """A row's id."""

    id: UUID


_STARTABLE = """
    SELECT id FROM fcon.delivery
    WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s AND state IN ('waiting', 'applying', 'reversing')
    ORDER BY commit_number, id
"""


def startable(tx: Transaction, route_id: UUID) -> list[UUID]:
    """The route's deliveries a sender may start, oldest first: waiting, or applying or reversing to resume."""
    return [row.id for row in tx.fetch_all(_Id, _STARTABLE, {"route_id": route_id})]
