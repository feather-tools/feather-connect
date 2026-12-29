"""Order: per route and slice, by commit number, ties by id, one writer at a time (design decision 3).

`lock_slices` takes the transaction lock of each route and slice, sorted, in a lock class of its
own; a seal takes them after its progress row, and `start` before it reads a slice's deliveries.
`start` lets a delivery go when every earlier one of its route and slice is done for ordering
(`fcon_sdk.core.order`) and none other is applying. A delivery of a version whose records moved
from other slices also waits behind every earlier one of the route in those slices not done for
ordering, or applying, so an older copy in flight there never lands last (several-triggers, design
decision 5; ADR 0061 point 4); it takes those slices' locks with its own. An earlier delivery of its
slice skipped or superseded since the slice's last applied one passes its own such waits on to it. Both ways: a delivery also
waits behind one applying in another slice whose version moved records from its own, such as a
replay of the old slice made while the new one sends; that one locked this slice when it started.
A delivery an operator makes of an older copy out of line (`OUT_OF_LINE`: a replay, a set-aside
record sent again) and a delivery of any other slice of the route wait for each other while one is
applying; while one waits for its turn, later deliveries of the route's other slices wait behind it,
so a busy route lets it in. A delivery of a slice's state with no version's moves (`STATE_KINDS`: a
route's start, a catch-up; or one that superseded another) and an applying delivery of another slice
at an earlier commit wait for each other. Such deliveries' starts take the route's lock alone, every
other start shares it, so they see each other.
`held_with_its_waits` gives what a delivery waits for in other slices, for an operator's skip to refuse. `start` opens a
`running` attempt holding a lease on the database's clock (ADR 0029), refuses while another
attempt's lease is live, and ends one whose lease passed as `crashed` (the design's adversarial
review, point 2).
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
from fcon_server.delivery.routes import route
from fcon_server.delivery.slices import state_of
from fcon_server.store.tables import DELIVERY_ATTEMPT
from fcon_server.store.transaction import Transaction

ORDER_LOCK_CLASS = 36  # the advisory lock class of route-and-slice locks (issue 36); sealing's is 35
LEASE = timedelta(seconds=30)  # an attempt's lease, renewed with each block, as the engine's claims' (#42)
_LOCK = """
    SELECT pg_advisory_xact_lock(%(lock_class)s,
        hashtext(%(tenant_id)s || ':' || %(route_id)s::text || ':' || %(partition_id)s::text))
"""


REPLAY_LOCK_CLASS = 207  # the advisory lock class of a route's starts as an out-of-line one sees them (issue 207)
# The kinds an operator makes of an older copy, out of its version's line: an old version replayed, a
# set-aside record sent again. A later version names no move back to their slice, so they wait apart.
OUT_OF_LINE = ("replay", "released")
# The kinds that send a slice's state with no version's moves: a route's start, a catch-up after a skip. A
# delivery that superseded another sends its slice's state too.
STATE_KINDS = ("starting", "catch_up")
_ROUTE_LOCK = "SELECT pg_advisory_xact_lock(%(lock_class)s, hashtext(%(tenant_id)s || ':' || %(route_id)s::text))"
_ROUTE_LOCK_SHARED = (
    "SELECT pg_advisory_xact_lock_shared(%(lock_class)s, hashtext(%(tenant_id)s || ':' || %(route_id)s::text))"
)


def _lock_route(tx: Transaction, route_id: UUID, *, is_out_of_line: bool) -> None:
    """Takes the route's lock of starts before any slice's: an out-of-line one's alone, any other's shared.

    So an out-of-line delivery and one of another slice never start side by side unseen by each other,
    while the route's other starts still go together.
    """
    query = _ROUTE_LOCK if is_out_of_line else _ROUTE_LOCK_SHARED
    tx.execute(query, {"lock_class": REPLAY_LOCK_CLASS, "route_id": route_id})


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

    The one waited behind may be in a slice the delivery's records moved from.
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


# An earlier delivery not done for ordering, or another one applying; ties at one commit go by id. One
# applying already passed the first test when it started, so it resumes behind none but another applying:
# a release made since at an earlier commit waits for it, crashed or not, never the two for each other.
# In a slice the records moved from, only one at an earlier commit counts, applying too, so two never wait for
# each other; at one commit a record is in one slice, so one at the same commit there holds none of its records.
# The wait goes the other way too: a delivery waits behind one applying in another slice whose version moved
# records from its own (a replay of the old slice, made at its old commit while the new slice sends). Of two
# applying at once only the later waits, so again never the two for each other. An out-of-line delivery
# (a replay or a resend, rare) and a delivery of any other slice of the route wait for each other while one
# is applying, the same way: an older copy names no move, nor does a later version once the move between
# was skipped. While an out-of-line delivery waits with nothing earlier of its own slice in front of it,
# every later delivery of another slice waits behind it, so it gets its turn on a busy route. A delivery of
# a slice's state names no move either: it and an applying delivery of another slice at an earlier commit
# wait for each other; at one commit a record is in one slice, so a route's starting deliveries never do.
_BLOCKER = """
    SELECT id, state FROM ((SELECT id, state, commit_number FROM fcon.delivery
    WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s AND partition_id = ANY(%(partition_ids)s::uuid[])
        AND id <> %(id)s
        AND (partition_id = %(partition_id)s OR commit_number < %(commit_number)s)
        AND (
            ((commit_number, id) < (%(commit_number)s, %(id)s) AND state <> ALL(%(done)s) AND %(is_applying)s IS FALSE)
            OR (state = 'applying'
                AND (partition_id = %(partition_id)s OR (commit_number, id) < (%(commit_number)s, %(id)s)))
        )
    ORDER BY commit_number, id LIMIT 1)
    UNION ALL
    (SELECT d.id, d.state, d.commit_number FROM fcon.delivery d
    JOIN fcon.version v ON v.tenant_id = d.tenant_id AND v.id = d.version_id
    WHERE d.tenant_id = %(tenant_id)s AND v.tenant_id = %(tenant_id)s AND d.route_id = %(route_id)s
        AND d.state = 'applying' AND d.partition_id <> %(partition_id)s
        AND %(partition_id)s = ANY(v.moved_from_partition_ids)
        AND (%(is_applying)s IS FALSE OR (d.commit_number, d.id) < (%(commit_number)s, %(id)s))
    ORDER BY d.commit_number, d.id LIMIT 1)
    UNION ALL
    (SELECT d.id, d.state, d.commit_number FROM fcon.delivery d
    WHERE d.tenant_id = %(tenant_id)s AND d.route_id = %(route_id)s AND d.state = 'applying'
        AND d.partition_id <> %(partition_id)s
        AND (%(is_applying)s IS FALSE OR (d.commit_number, d.id) < (%(commit_number)s, %(id)s))
        AND (d.kind = ANY(%(out_of_line)s) OR %(is_out_of_line)s
            OR (%(sends_state)s AND d.commit_number < %(commit_number)s)
            OR (d.commit_number > %(commit_number)s AND (d.kind = ANY(%(state_kinds)s) OR EXISTS (
                SELECT FROM fcon.delivery s WHERE s.tenant_id = %(tenant_id)s AND s.superseded_by_id = d.id))))
    ORDER BY d.commit_number, d.id LIMIT 1)
    UNION ALL
    (SELECT r.id, r.state, r.commit_number FROM fcon.delivery r
    WHERE r.tenant_id = %(tenant_id)s AND r.route_id = %(route_id)s AND r.state = 'waiting'
        AND r.partition_id <> %(partition_id)s AND r.kind = ANY(%(out_of_line)s) AND %(is_applying)s IS FALSE
        AND (r.commit_number, r.id) < (%(commit_number)s, %(id)s)
        AND NOT EXISTS (
            SELECT FROM fcon.delivery o
            WHERE o.tenant_id = %(tenant_id)s AND o.route_id = r.route_id AND o.partition_id = r.partition_id
                AND (o.commit_number, o.id) < (r.commit_number, r.id) AND o.state <> ALL(%(done)s))
    ORDER BY r.commit_number, r.id LIMIT 1)) AS found
    ORDER BY commit_number, id LIMIT 1
"""


@dataclass(frozen=True)
class _MovedFrom:
    """The slices a version's records moved from."""

    moved_from_partition_ids: list[UUID]


# The slices the delivery's version moved records from, and those of each earlier delivery of its route and
# slice done for ordering without landing (skipped, superseded, lost) since the slice's last applied one:
# such a delivery no longer holds the slice's line, so what it waited for passes to those after it (#207).
_MOVED_FROM = """
    SELECT version.moved_from_partition_ids FROM fcon.version AS version
    WHERE version.tenant_id = %(tenant_id)s AND version.id = %(version_id)s
    UNION ALL
    SELECT version.moved_from_partition_ids FROM fcon.delivery AS earlier
    JOIN fcon.version AS version ON version.tenant_id = earlier.tenant_id AND version.id = earlier.version_id
    WHERE earlier.tenant_id = %(tenant_id)s AND version.tenant_id = %(tenant_id)s
        AND earlier.route_id = %(route_id)s AND earlier.partition_id = %(partition_id)s
        AND earlier.state IN ('skipped', 'superseded', 'lost') AND cardinality(version.moved_from_partition_ids) > 0
        AND (earlier.commit_number, earlier.id) < (%(commit_number)s, %(id)s)
        AND NOT EXISTS (
            SELECT FROM fcon.delivery AS applied
            WHERE applied.tenant_id = %(tenant_id)s AND applied.route_id = earlier.route_id
                AND applied.partition_id = earlier.partition_id AND applied.state = 'applied'
                AND (applied.commit_number, applied.id) > (earlier.commit_number, earlier.id)
                AND (applied.commit_number, applied.id) < (%(commit_number)s, %(id)s))
"""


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
    moved_from = slices_moved_from(tx, found)
    _lock_route(tx, found.route_id, is_out_of_line=found.kind in OUT_OF_LINE or _sends_state(tx, found))
    lock_slices(tx, [(found.route_id, partition_id) for partition_id in (found.partition_id, *moved_from)])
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
    blocker = _waits_behind(tx, delivery, moved_from)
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
    """What the delivery waits behind as `start` would judge it now, taking no lock: for a page to show."""
    return _waits_behind(tx, delivery, slices_moved_from(tx, delivery))


def held_with_its_waits(tx: Transaction, delivery_id: UUID) -> tuple[Delivery, WaitingBehind | None]:
    """The delivery, its row locked after the locks `start` takes; and the first delivery of another slice it waits behind.

    For an operator's skip: a skipped delivery is done for ordering, so a later one of its slice
    would no longer wait for what this one waits for in another slice (several-triggers, decision 5).
    """
    found = ledger.read(tx, delivery_id)
    moved_from = slices_moved_from(tx, found)
    lock_slices(tx, [(found.route_id, partition_id) for partition_id in (found.partition_id, *moved_from)])
    delivery = ledger.read(tx, delivery_id, held=True)
    params = _order_params(tx, delivery, moved_from) | {"partition_ids": moved_from}  # other slices only
    blocker = tx.fetch_one(_Blocker, _BLOCKER, params)
    return delivery, None if blocker is None else WaitingBehind(blocker.id, blocker.state)


def _waits_behind(tx: Transaction, delivery: Delivery, moved_from: list[UUID]) -> WaitingBehind | None:
    """The first delivery of its slice, or of those its records moved from, the delivery waits behind; None for none."""
    blocker = tx.fetch_one(_Blocker, _BLOCKER, _order_params(tx, delivery, moved_from))
    return None if blocker is None else WaitingBehind(blocker.id, blocker.state)


def slices_moved_from(tx: Transaction, delivery: Delivery) -> list[UUID]:
    """The other slices whose earlier deliveries the delivery waits for: where its version's records moved from.

    And where those of an earlier delivery of its slice that was skipped or superseded since the
    slice's last applied one moved from (`_MOVED_FROM`). Sorted, each once.
    """
    params = {
        "version_id": delivery.version_id,
        "route_id": delivery.route_id,
        "partition_id": delivery.partition_id,
        "commit_number": delivery.commit_number,
        "id": delivery.id,
    }
    found = tx.fetch_all(_MovedFrom, _MOVED_FROM, params)
    slices = {partition_id for version in found for partition_id in version.moved_from_partition_ids}
    return sorted(slices - {delivery.partition_id})


_SUPERSEDED_ANOTHER = (
    "SELECT EXISTS (SELECT FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND superseded_by_id = %(id)s) AS found"
)


@dataclass(frozen=True)
class _Found:
    """Whether a row was found."""

    found: bool


def _sends_state(tx: Transaction, delivery: Delivery) -> bool:
    """Whether the delivery sends its slice's state with no version's moves: a route's start, a catch-up, a superseder."""
    if delivery.kind in STATE_KINDS:
        return True
    found = tx.fetch_one(_Found, _SUPERSEDED_ANOTHER, {"id": delivery.id})
    return found is not None and found.found


def _order_params(tx: Transaction, delivery: Delivery, moved_from: list[UUID]) -> dict[str, object]:
    """The parameters of the query that finds what the delivery waits behind, in its slice or those it moved from."""
    return {
        "id": delivery.id,
        "route_id": delivery.route_id,
        "partition_id": delivery.partition_id,
        "partition_ids": [delivery.partition_id, *moved_from],
        "commit_number": delivery.commit_number,
        "done": sorted(DONE_FOR_ORDERING),
        "is_applying": delivery.state == "applying",
        "is_out_of_line": delivery.kind in OUT_OF_LINE,
        "out_of_line": list(OUT_OF_LINE),
        "sends_state": _sends_state(tx, delivery),
        "state_kinds": list(STATE_KINDS),
    }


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
