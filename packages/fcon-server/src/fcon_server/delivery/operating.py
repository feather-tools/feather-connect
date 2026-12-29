"""An operator's moves of deliveries, and a version lost (design decision 5, as the design stands after eleven rounds).

Each takes the caller's transaction, whose context names the operator and carries the reason the
audit records keep; the reason given is also kept on the delivery. Each takes the delivery's
route-and-slice lock before it reads, then the delivery's row (the lock order of the design).

- `retry`: failed → waiting, with the route's full tries.
- `skip`: waiting, held or failed → skipped; one ever tried (but for an attempt that only held it
  for approval), or that superseded another, is followed by a `catch_up` sending the slice's state at the dataset's last commit, pinned at once; an open catch-up already standing
  there is the one, and none is made.
- `supersede`: failed → superseded by a later delivery of its slice that holds everything (a
  complete version, or a state already); a changes-only one is refused, naming its version. One
  with no attempt yet is switched to send the slice's state.
- `replay`: a new delivery of a kept version, refused while a newer delivery of the slice is
  waiting, applying or applied, and for a version lost or expired; it gets the replayed one's lookup pins.
- `reverse`: applied → reversing, for the delivery of its slice applied last, when no later one
  is applying or has a block done, and its destination can reverse; `reverse_again` and
  `give_up_reverse` move a stuck reverse, never while a sender holds its lease. The sender ends a
  reverse with `end_reverse`, which puts back what the delivery's cross-references replaced.
- `mark_lost`: a version lost marks its deliveries lost.
"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from fcon_server.data import lookups
from fcon_server.data.snapshot import pin
from fcon_server.delivery import ledger
from fcon_server.delivery.ledger import FINAL, Delivery
from fcon_server.delivery.making import NewDelivery, add_delivery, pin_reason
from fcon_server.delivery.order import Started, lock_route_of, lock_slices
from fcon_server.delivery.routes import Route, moves_records, route
from fcon_server.delivery.sending import check_running, running_delivery
from fcon_server.store.tables import DELIVERY, DELIVERY_ATTEMPT
from fcon_server.store.transaction import Transaction


class OperationRefusedError(Exception):
    """An operator's move the ledger refuses; the message says why, naming what stands in the way."""


def _locked(tx: Transaction, delivery_id: UUID) -> Delivery:
    """The delivery, read after its route-and-slice lock is taken, its row locked."""
    found = ledger.read(tx, delivery_id)
    lock_slices(tx, [(found.route_id, found.partition_id)])
    return ledger.read(tx, delivery_id, held=True)


def retry(tx: Transaction, delivery_id: UUID) -> None:
    """Sends a failed delivery again: failed → waiting, its tries counted afresh.

    Raises `OperationRefusedError` while a newer delivery that may have written at the destination
    with nothing recorded is failed or waiting again after a try (`refuse_if_written`).
    """
    delivery = _locked(tx, delivery_id)
    refuse_if_written(tx, delivery)
    ledger.move(tx, delivery, "waiting")


def refuse_if_written(tx: Transaction, delivery: Delivery) -> None:
    """Refuses to send the delivery's older copies while a newer delivery may have written with nothing recorded.

    One failed, or waiting again after a try, in the slice or, on a route whose records can move, in
    any slice: the check before sending could not leave the older copy out (convention 20; #207 round 8).
    """
    params = {
        "route_id": delivery.route_id,
        "partition_id": delivery.partition_id,
        "commit_number": delivery.commit_number,
        "whole_route": moves_records(tx, delivery.dataset_id),
    }
    written = tx.fetch_one(_Newer, _MAY_HAVE_WRITTEN, params)
    if written is not None:
        raise OperationRefusedError(
            f"version {written.number} of the route is {written.state} and may have written at the destination:"
            " retry it, or skip it once the destination is checked, first"
        )


@dataclass(frozen=True)
class _Commit:
    """A dataset's last commit number."""

    last_commit_number: int


_LAST_COMMIT = """
    SELECT last_commit_number FROM fcon.dataset_progress
    WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s
"""


@dataclass(frozen=True)
class _Id:
    """A row's id."""

    id: UUID


_OPEN_CATCH_UP = """
    SELECT id FROM fcon.delivery
    WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s AND partition_id = %(partition_id)s
        AND commit_number = %(commit_number)s AND kind = 'catch_up'
        AND state IN ('waiting', 'held', 'applying', 'failed', 'reversing')
"""


def skip(tx: Transaction, delivery_id: UUID, reason: str) -> UUID | None:
    """Skips the delivery, saying why; gives the catch-up that follows one that needs it, else None.

    One that was ever tried, or that superseded another, needs one (round 9).
    """
    delivery = _locked(tx, delivery_id)
    ledger.move(tx, delivery, "skipped", {"reason": reason})
    if _was_tried(tx, delivery.id) or superseded_another(tx, delivery.id):
        return catch_up_after(tx, delivery)
    return None


def catch_up_after(tx: Transaction, skipped: Delivery) -> UUID | None:
    """The catch-up after a skipped delivery: its slice's state at the dataset's last commit, pinned at once.

    An open catch-up of the slice already standing there is given instead of a new one.
    """
    progress = tx.fetch_one(_Commit, _LAST_COMMIT, {"dataset_id": skipped.dataset_id})
    commit = skipped.commit_number if progress is None else progress.last_commit_number
    params = {"route_id": skipped.route_id, "partition_id": skipped.partition_id, "commit_number": commit}
    standing = tx.fetch_one(_Id, _OPEN_CATCH_UP, params)
    if standing is not None:
        return standing.id
    new = NewDelivery(skipped.partition_id, None, commit, "catch_up", "state", reason=f"after skipping {skipped.id}")
    return add_delivery(tx, skipped.dataset_id, route(tx, skipped.route_id), new)


def superseded_another(tx: Transaction, delivery_id: UUID) -> bool:
    """Whether the delivery superseded another."""
    found = tx.fetch_one(
        _Id,
        "SELECT id FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND superseded_by_id = %(id)s LIMIT 1",
        {"id": delivery_id},
    )
    return found is not None


@dataclass(frozen=True)
class _Version:
    """A delivery's version: its number in the slice, its kind and its state."""

    number: int
    kind: str
    state: str


_VERSION = "SELECT number, kind, state FROM fcon.version WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


def _version(tx: Transaction, delivery: Delivery) -> _Version | None:
    """The delivery's version, or None for one that sends a state."""
    if delivery.version_id is None:
        return None
    return tx.fetch_one(_Version, _VERSION, {"id": delivery.version_id})


def _has_attempt(tx: Transaction, delivery_id: UUID) -> bool:
    """Whether the delivery has been started at least once."""
    found = tx.fetch_one(
        _Id,
        "SELECT id FROM fcon.delivery_attempt WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s LIMIT 1",
        {"id": delivery_id},
    )
    return found is not None


def _was_tried(tx: Transaction, delivery_id: UUID) -> bool:
    """Whether an attempt may have sent something of the delivery: any but one that held it for approval instead."""
    found = tx.fetch_one(
        _Id,
        "SELECT id FROM fcon.delivery_attempt WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s"
        " AND state <> 'held' LIMIT 1",
        {"id": delivery_id},
    )
    return found is not None


def was_partly_sent(tx: Transaction, delivery_id: UUID) -> bool:
    """Whether an attempt started to send a block of the delivery, so the destination may hold part of it."""
    found = tx.fetch_one(
        _Id,
        "SELECT id FROM fcon.delivery_attempt WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s"
        " AND block_started IS NOT NULL LIMIT 1",
        {"id": delivery_id},
    )
    return found is not None


def supersede(tx: Transaction, failed_id: UUID, by_id: UUID) -> None:
    """Supersedes a failed delivery by a later one of its slice that holds everything.

    Raises `OperationRefusedError` for one of another route or slice, one not later, one held or
    that will send nothing (skipped, superseded, reversed, lost), or one whose version holds only
    changes ("version N holds only changes"). Raises `StateMoveError` for one that is not failed.
    """
    failed = _locked(tx, failed_id)
    by = ledger.read(tx, by_id, held=True)
    if (by.route_id, by.partition_id) != (failed.route_id, failed.partition_id):
        raise OperationRefusedError("a delivery is superseded only by one of its route and slice")
    if (by.commit_number, by.id) <= (failed.commit_number, failed.id):
        raise OperationRefusedError("a delivery is superseded only by a later one")
    if by.state == "held":
        raise OperationRefusedError(f"delivery {by.id} is held: a held delivery supersedes nothing")
    if by.state not in {"waiting", "applying", "applied", "failed"}:
        raise OperationRefusedError(f"delivery {by.id} is {by.state}: it sends nothing, so it supersedes nothing")
    if by.content in {"records", "kept"}:
        raise OperationRefusedError(f"delivery {by.id} sends only released records: it does not hold the slice")
    version = _version(tx, by)
    if by.content == "changes" and version is not None and version.kind != "complete":
        raise OperationRefusedError(f"version {version.number} holds only changes")
    if by.content == "changes" and not _has_attempt(tx, by.id):
        pin_id = pin(tx, by.dataset_id, by.commit_number, pin_reason(by.id))
        tx.update(DELIVERY, {"id": by.id}, {"content": "state", "pin_id": pin_id}, by.row_version)
    reason = f"superseded by {by.id}"
    ledger.move(tx, failed, "superseded", {"reason": reason, "superseded_by_id": by.id})


@dataclass(frozen=True)
class _Newer:
    """A newer delivery of a slice, with its version's number and its state."""

    id: UUID
    number: int | None
    state: str


_NEWER = """
    SELECT d.id, v.number, d.state FROM fcon.delivery d
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = d.version_id
    WHERE d.tenant_id = %(tenant_id)s AND d.route_id = %(route_id)s AND d.partition_id = %(partition_id)s
        AND d.commit_number > %(commit_number)s AND d.state IN ('waiting', 'applying', 'applied', 'reversing')
    ORDER BY d.commit_number DESC, d.id DESC LIMIT 1
"""

# A newer delivery of the slice, or of the route when its records can move, that may have written at
# the destination with nothing recorded: one failed, or waiting again after an attempt (a budget wait).
_MAY_HAVE_WRITTEN = """
    SELECT d.id, v.number, d.state FROM fcon.delivery d
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = d.version_id
    WHERE d.tenant_id = %(tenant_id)s AND d.route_id = %(route_id)s
        AND (d.partition_id = %(partition_id)s OR %(whole_route)s) AND d.commit_number > %(commit_number)s
        AND (d.state = 'failed' OR (d.state = 'waiting' AND EXISTS (
            SELECT FROM fcon.delivery_attempt a WHERE a.tenant_id = %(tenant_id)s AND a.delivery_id = d.id)))
    ORDER BY d.commit_number DESC, d.id DESC LIMIT 1
"""


def replay(tx: Transaction, delivery_id: UUID, reason: str) -> UUID:
    """Makes a new delivery of the delivery's version, saying why; gives its id.

    Raises `OperationRefusedError` for a delivery with no version, a version lost or expired, or
    while a newer delivery of the slice is waiting, applying, applied or being reversed, naming its version.
    Also while a newer one may have written at the destination with nothing recorded (`refuse_if_written`).
    """
    delivery = _locked(tx, delivery_id)
    version = _version(tx, delivery)
    if version is None or delivery.version_id is None:
        raise OperationRefusedError("only a delivery of a version is replayed")
    if version.state != "sealed":
        raise OperationRefusedError(f"version {version.number} is {version.state}")
    params = {
        "route_id": delivery.route_id,
        "partition_id": delivery.partition_id,
        "commit_number": delivery.commit_number,
    }
    newer = tx.fetch_one(_Newer, _NEWER, params)
    if newer is not None:
        raise OperationRefusedError(f"version {newer.number} of the slice is {newer.state}")
    refuse_if_written(tx, delivery)
    found = route(tx, delivery.route_id)
    content = "state" if found.replaces_slices else "changes"
    new = NewDelivery(
        delivery.partition_id,
        delivery.version_id,
        delivery.commit_number,
        "replay",
        content,
        reason=reason,
        replay_of_id=delivery.id,
    )
    made = add_delivery(tx, delivery.dataset_id, found, new)
    if made is None:  # pragma: no cover - a replay has no unique rule
        raise OperationRefusedError("the replay was not made")
    lookups.copy_pins(tx, delivery.id, made)
    return made


@dataclass(frozen=True)
class _Applied:
    """A delivery of the slice as reversing reads it: when it was applied, its state, its version's number."""

    id: UUID
    applied_at: datetime | None
    state: str
    number: int | None
    has_block: bool
    commit_number: int


# The deliveries of the slice, or of every slice of the route where they apply one at a time.
_SLICE = """
    SELECT d.id, d.applied_at, d.state, v.number, d.commit_number,
        EXISTS (SELECT FROM fcon.delivery_block b WHERE b.tenant_id = %(tenant_id)s AND b.delivery_id = d.id)
            AS has_block
    FROM fcon.delivery d
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = d.version_id
    WHERE d.tenant_id = %(tenant_id)s AND d.route_id = %(route_id)s
        AND (d.partition_id = %(partition_id)s OR %(whole_route)s)
"""
_CLASH = """
    SELECT id FROM fcon.delivery
    WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s AND partition_id = %(partition_id)s
        AND commit_number = %(commit_number)s AND kind = %(kind)s AND id <> %(id)s
        AND state IN ('waiting', 'held', 'applying', 'failed', 'reversing')
"""


def _named(delivery: _Applied) -> str:
    """A delivery as a refusal names it: its id, and its version's number when it has one."""
    return f"delivery {delivery.id}" + ("" if delivery.number is None else f" (version {delivery.number})")


def _refuse_reverse(tx: Transaction, delivery: Delivery, found: Route) -> None:
    """Refuses a reverse the design does not allow, naming what stands in the way.

    Where the route's slices apply one at a time, it judges every slice's deliveries, not its own
    slice's only: only the route's last applied delivery is reversed, and none while another is
    being sent or reversed, so a reverse never runs beside a newer copy, nor waits in a ring with a
    replay and a retry (#207 round 6).
    """
    if not found.can_reverse:
        raise OperationRefusedError(f"the destination of {found.name} cannot reverse")
    whole_route = moves_records(tx, delivery.dataset_id)
    params = {"route_id": delivery.route_id, "partition_id": delivery.partition_id}
    rows = tx.fetch_all(_Applied, _SLICE, params | {"whole_route": whole_route})
    this = next(row for row in rows if row.id == delivery.id)
    applied = [row for row in rows if row.applied_at is not None]
    last = max(applied, key=lambda row: (row.applied_at, row.id))
    if last.id != delivery.id:
        done = "was reversed" if last.state == "reversed" else "was applied"
        raise OperationRefusedError(f"{_named(last)} {done} after this one was applied")
    later = [row for row in rows if (row.commit_number, row.id) > (this.commit_number, this.id)]
    sending = [row for row in rows if row.id != this.id and row.state in {"applying", "reversing"}]
    later_busy = [row for row in later if row.state == "applying" or (row.state not in FINAL and row.has_block)]
    busy = next(iter((sending if whole_route else []) + later_busy), None)
    if busy is not None:
        raise OperationRefusedError(f"{_named(busy)} is being delivered")
    if delivery.kind in {"starting", "catch_up", "moved_out"}:
        clash = tx.fetch_one(
            _Id, _CLASH, {**params, "commit_number": delivery.commit_number, "kind": delivery.kind, "id": delivery.id}
        )
        if clash is not None:
            raise OperationRefusedError(f"delivery {clash.id} of the same kind and commit is open")


@dataclass(frozen=True)
class _Gone:
    """A change released into a delivery whose kept copy was dropped."""

    id: UUID


_KEPT_GONE = """
    SELECT id FROM fcon.waiting_record
    WHERE tenant_id = %(tenant_id)s AND released_delivery_id = %(delivery_id)s AND kept_block_id IS NULL
    LIMIT 1
"""


def reverse(tx: Transaction, delivery_id: UUID, reason: str) -> None:
    """Starts undoing an applied delivery at its destination, saying why: applied → reversing.

    A state delivery is pinned again until its reverse ends, so its slice stays readable.

    Raises `OperationRefusedError` when the destination cannot reverse, when what an approval sent
    is no longer kept, when another delivery of the slice was applied or reversed after this one, while a later one is applying or has a
    block done, or when an open delivery of its kind stands at its commit.
    """
    lock_route_of(tx, ledger.read(tx, delivery_id))  # before the slice's, as a start takes them
    delivery = _locked(tx, delivery_id)
    if delivery.state != "applied":
        raise ledger.StateMoveError(f"a {delivery.state} delivery cannot be reversed")
    _refuse_reverse(tx, delivery, route(tx, delivery.route_id))
    if delivery.content == "kept" and tx.fetch_one(_Gone, _KEPT_GONE, {"delivery_id": delivery.id}) is not None:
        # Undoing sends what was approved again, and it is no longer kept (adversarial review, round 1).
        raise OperationRefusedError(
            f"delivery {delivery.id} sent approved changes that are no longer kept, so it can't be undone from "
            "here: undo them at the destination"
        )
    values: dict[str, object] = {"reason": reason}
    if delivery.content == "state":  # its pin went at applied; the reverse reads the state again
        values["pin_id"] = pin(tx, delivery.dataset_id, delivery.commit_number, pin_reason(delivery.id))
    ledger.move(tx, delivery, "reversing", values)


@dataclass(frozen=True)
class _Live:
    """Whether a running attempt holds a live lease."""

    is_live: bool


_LIVE = """
    SELECT bool_or(lease_ends_at > statement_timestamp()) AS is_live FROM fcon.delivery_attempt
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s AND state = 'running'
"""


def _stuck(tx: Transaction, delivery_id: UUID) -> Delivery:
    """A reversing delivery no sender holds, locked; refuses one being delivered."""
    delivery = _locked(tx, delivery_id)
    found = tx.fetch_one(_Live, _LIVE, {"delivery_id": delivery.id})
    if found is not None and found.is_live:
        raise OperationRefusedError(f"delivery {delivery.id} is being delivered")
    return delivery


def reverse_again(tx: Transaction, delivery_id: UUID, reason: str) -> None:
    """Tries a stuck reverse again with fresh tries, saying why: reversing → reversing."""
    ledger.move(tx, _stuck(tx, delivery_id), "reversing", {"reason": reason})


def give_up_reverse(tx: Transaction, delivery_id: UUID, reason: str) -> None:
    """Gives up a stuck reverse, saying why: reversing → applied; its cross-references stay as they are."""
    ledger.move(tx, _stuck(tx, delivery_id), "applied", {"reason": reason})


# Only the references still the reversed delivery's own; a previous value from a delivery since
# reversed, or none (the delivery made the row), removes the row.
_REMOVE_OWN = """
    DELETE FROM fcon.cross_reference x
    WHERE x.tenant_id = %(tenant_id)s AND x.route_id = %(route_id)s AND x.delivery_id = %(delivery_id)s
        AND (x.prev_delivery_id IS NULL OR EXISTS (
            SELECT FROM fcon.delivery p
            WHERE p.tenant_id = %(tenant_id)s AND p.id = x.prev_delivery_id AND p.state = 'reversed'))
"""
_RESTORE_OWN = """
    UPDATE fcon.cross_reference SET destination_id = prev_dest_id, applied_commit = prev_applied_commit,
        delivery_id = prev_delivery_id, is_deleted = prev_is_deleted, prev_dest_id = NULL,
        prev_applied_commit = NULL, prev_delivery_id = NULL, prev_is_deleted = NULL,
        updated_at = %(stamped_at)s, updated_by = %(stamped_by)s, row_version = row_version + 1
    WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s AND delivery_id = %(delivery_id)s
"""


def end_reverse(tx: Transaction, attempt: Started) -> None:
    """Ends a reverse the destination made: the references it set put back as they were, then reversed.

    For the sender, checked as every sender's service is.
    """
    delivery = running_delivery(tx, attempt)
    running = check_running(tx, attempt)
    params = {"route_id": delivery.route_id, "delivery_id": delivery.id}
    tx.execute(_REMOVE_OWN, params)
    tx.execute(_RESTORE_OWN, {**params, **tx.stamp()})
    tx.update(DELIVERY_ATTEMPT, {"id": running.id}, {"state": "succeeded", "ended_at": tx.now()}, running.row_version)
    ledger.move(tx, delivery, "reversed")


_OF_VERSION = (
    "SELECT"
    + ledger.DELIVERY_COLUMNS
    + """FROM fcon.delivery
    WHERE tenant_id = %(tenant_id)s AND version_id = %(version_id)s AND state <> 'lost' ORDER BY id FOR UPDATE"""
)


def mark_lost(tx: Transaction, version_id: UUID) -> None:
    """Marks every delivery of a version lost: its version is lost."""
    for delivery in tx.fetch_all(Delivery, _OF_VERSION, {"version_id": version_id}):
        ledger.move(tx, delivery, "lost")
