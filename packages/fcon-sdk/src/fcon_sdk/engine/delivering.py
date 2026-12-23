"""Delivering sealed versions to a route: keys, `find()`, `write`, outcomes, retries and crashes (#49 points 3 and 6; #42 point 4).

Each new version gets a delivery per route. A route's deliveries go strictly in order within a
slice: one waits while an earlier one of its slice is not done (`fcon_sdk.core.order.may_start`).
A delivery sends its version's sealed blocks one to one (a `replace_slice` route gets the slice's
complete records instead, pinned when the delivery is made); each upsert and delete goes through
the route's record and table transforms with its key's stored pieces (`fcon_sdk.core.route_pieces`), and each piece
gets the idempotency key of its delivery, block and `change_id` (`fcon_sdk.core.keys`).
`maybe_sent`, the `find()` calls and a missing outcome follow `fcon_sdk.core.sending`. `Retry` and other errors are passing:
the engine waits on its clock and tries again, up to the policy's tries; `Fail` and a programming
error fail the delivery at once; a crash (`Killed`) spends no try, and three fail the delivery.
"""

import traceback
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import timedelta

from fcon_sdk.changes import Change, ChangeBlock, Fail, Outcome, Outcomes, Retry
from fcon_sdk.connectors import Context, Destination
from fcon_sdk.core.keys import block_key, change_id, idem_key
from fcon_sdk.core.order import may_start
from fcon_sdk.core.route_pieces import RouteShaping, block_pieces
from fcon_sdk.core.sending import find_before_write, is_maybe_sent, outcomes_or_retry
from fcon_sdk.declarations import Route
from fcon_sdk.engine.clock import ControlledClock
from fcon_sdk.engine.context import Killed
from fcon_sdk.engine.results import LedgerEntry, SetAside
from fcon_sdk.engine.store import Delivery, Entry, RouteId, Store, Version

PROGRAMMING_ERRORS = (TypeError, KeyError, AttributeError, NameError)  # lasting errors of the block (#49 round 2)
CRASHES_THAT_FAIL = 3  # host crashes caused by the task before it fails (#42 point 6)


@dataclass(frozen=True)
class RetryPolicy:
    """How a delivery retries: its tries, the first wait (doubled each time) and the cap on a destination's own wait.

    Issue 42's defaults: six tries over about half an hour; not randomised here (design decision 4).
    """

    tries: int = 6
    first_wait: timedelta = timedelta(minutes=1)
    longest_asked_wait: timedelta = timedelta(hours=1)

    def wait(self, tries_spent: int, asked: timedelta | None) -> timedelta:
        """The wait before the next try: the destination's, capped, else the first wait doubled for each try spent."""
        if asked is not None:
            return min(asked, self.longest_asked_wait)
        return self.first_wait * 2 ** (tries_spent - 1)


@dataclass
class RouteReport:
    """What one run did on one route: the changes its destination took, the records set aside, the ledger."""

    received: list[Change] = field(default_factory=list[Change])
    set_aside: list[SetAside] = field(default_factory=list[SetAside])
    ledger: list[LedgerEntry] = field(default_factory=list[LedgerEntry])


@dataclass(frozen=True)
class Sending:
    """Everything one route's sending needs in one run: the store, the route, how it shapes, its destination and `ctx`, the clock."""

    store: Store
    route_id: RouteId
    shaping: RouteShaping
    destination: Destination
    ctx: Context
    clock: ControlledClock
    policy: RetryPolicy
    report: RouteReport


def _complete_blocks(store: Store, version: Version, block_size: int) -> tuple[tuple[Entry, ...], ...]:
    """The slice's every present record, as of now, in blocks: a `replace_slice` route's complete version."""
    snapshot = store.snapshot.get(version.dataset, {})
    states = store.dataset_state(version.dataset)
    entries = [
        Entry("upsert", key, record)
        for key, record in snapshot.items()
        if states[key].present and states[key].partition_key == version.partition_key
    ]
    return tuple(tuple(entries[at : at + block_size]) for at in range(0, len(entries), block_size)) or ((),)


def add_deliveries(store: Store, route_id: RouteId, route: Route, versions: Iterable[Version], block_size: int) -> None:
    """Makes a waiting delivery of each new version for the route."""
    for version in versions:
        complete = route.write_mode == "replace_slice"
        delivery = Delivery(
            store.new_id("delivery"),
            store.tenant,
            route_id,
            version,
            kind="complete" if complete else "changes",
            blocks=_complete_blocks(store, version, block_size) if complete else version.blocks,
        )
        store.deliveries.setdefault(route_id, []).append(delivery)


def _changes(
    sending: Sending, entries: Iterable[Entry], key: str, maybe_sent: bool
) -> tuple[list[Change], list[Entry]]:
    """The block's changes with their keys and the destination ids known; and the deletes the destination skips.

    Each entry, with its key's stored pieces, goes through the route's record and table transforms
    (`fcon_sdk.core.route_pieces.block_pieces`), which may change it, leave it out, split an
    upsert into pieces, or delete every stored piece with `Delete()`; a stored piece the record no
    longer makes stays. A delete reaches them with the key's last stored content; a key the route
    never received has no pieces to delete. A destination that skips deletes gets none, a
    transform's `Delete()` included.
    """
    sources: list[Change] = []
    skipped: list[Entry] = []
    for entry in entries:
        if entry.op == "delete" and sending.destination.deletes == "skip":
            skipped.append(entry)
            continue
        pieces = dict(sending.store.pieces(sending.route_id, entry.key))
        piece = change_id(entry.key)
        sources.append(Change(piece, entry.op, entry.key, entry.record, idem_key(key, piece), pieces, maybe_sent))
    pieces = list(block_pieces(sources, sending.shaping, sending.ctx, key).sent)
    if sending.destination.deletes == "skip":
        pieces = [piece for piece in pieces if piece.op != "delete"]
    return pieces, skipped


def _entry(sending: Sending, delivery: Delivery, block: ChangeBlock, change: Change) -> LedgerEntry:
    """One change's ledger entry for this attempt, unanswered with the delivery's reason until an outcome replaces it."""
    return LedgerEntry(
        tenant=delivery.tenant,
        route=sending.route_id[1],
        delivery_id=delivery.id,
        block_no=block.block_no,
        block_key=block.block_key,
        attempt=delivery.attempts,
        change_id=change.change_id,
        key=change.key,
        op=change.op,
        idem_key=change.idem_key,
        maybe_sent=change.maybe_sent,
        status="unanswered",
        at=sending.clock.now(),
        reason=delivery.reason,
    )


def _answered(entry: LedgerEntry, outcome: Outcome, *, found: bool) -> LedgerEntry:
    """The entry with the change's outcome, and whether `find()` gave it."""
    return replace(entry, status=outcome.status, dest_id=outcome.dest_id, reason=outcome.reason, found=found)


def _record(sending: Sending, delivery: Delivery, block: ChangeBlock, outcomes: Outcomes, found: Outcomes) -> None:
    """Keeps each change's outcome: the ledger, what the destination took, the cross-references, the set-aside records."""
    for change in block.changes:
        outcome = outcomes[change.change_id]
        entry = _entry(sending, delivery, block, change)
        sending.report.ledger.append(_answered(entry, outcome, found=change.change_id in found))
        pieces = sending.store.pieces(sending.route_id, change.key)
        if outcome.status == "refused":
            reason = outcome.reason or "refused by the destination"
            sending.report.set_aside.append(SetAside(change.key, reason, sending.route_id[1]))
        elif change.op == "delete":
            pieces.pop(change.change_id, None)
            sending.report.received.append(change)
        else:
            pieces[change.change_id] = outcome.dest_id or pieces.get(change.change_id)
            sending.report.received.append(change)


def _end_attempt(sending: Sending, delivery: Delivery, block: ChangeBlock, reason: str, *, failed: bool) -> None:
    """Ends an attempt that gave no outcome: every change unanswered, and the delivery failed when `failed`."""
    delivery.reason = reason
    if failed:
        delivery.state = "failed"
    sending.report.ledger += [_entry(sending, delivery, block, change) for change in block.changes]


def _passing(sending: Sending, delivery: Delivery, block: ChangeBlock, reason: str, asked: timedelta | None) -> None:
    """A passing error: spends a try, then waits on the clock, or fails the delivery after the last try."""
    delivery.tries += 1
    last = delivery.tries >= sending.policy.tries
    _end_attempt(
        sending, delivery, block, f"gave up after {delivery.tries} tries: {reason}" if last else reason, failed=last
    )
    if not last:
        sending.clock.wait(sending.policy.wait(delivery.tries, asked))


def _programming_error(err: Exception) -> str:
    """A programming error as a delivery's reason: its traceback, so the developer sees where it came from."""
    return "".join(traceback.format_exception(err)).strip()


def _attempt(sending: Sending, delivery: Delivery, block: ChangeBlock) -> bool:
    """Sends one block once; true when its outcomes are recorded, false when it must be tried again or failed."""
    delivery.attempts += 1
    delivery.started.add(block.block_no)  # the "block started" mark, before anything is sent
    try:
        found, rest = find_before_write(sending.destination, sending.ctx, block)
        written = (
            sending.destination.write(sending.ctx, rest) if rest.changes or block.kind == "complete" else Outcomes()
        )
        outcomes = outcomes_or_retry(block, Outcomes({**written, **found}))
    except Killed:
        delivery.crashes += 1
        crashed = delivery.crashes >= CRASHES_THAT_FAIL
        _end_attempt(sending, delivery, block, f"the destination crashed ({delivery.crashes})", failed=crashed)
        return False
    except Fail as err:
        _end_attempt(sending, delivery, block, err.reason, failed=True)
        return False
    except Retry as err:
        _passing(sending, delivery, block, err.reason or "the destination asked to try again", err.after)
        return False
    except PROGRAMMING_ERRORS as err:
        _end_attempt(sending, delivery, block, _programming_error(err), failed=True)
        return False
    except Exception as err:  # noqa: BLE001  # an unclassified error is passing (#49 round 2, fix 1)
        _passing(sending, delivery, block, f"{type(err).__name__}: {err}", None)
        return False
    _record(sending, delivery, block, outcomes, found)
    return True


def _send(sending: Sending, delivery: Delivery) -> None:
    """Sends each block in turn, retrying it until its outcomes are recorded or the delivery fails."""
    delivery.state = "applying"
    for block_no, entries in enumerate(delivery.blocks):
        key = block_key(delivery.id, block_no)
        while delivery.state == "applying":
            # A block's outcomes end its attempts, so an earlier attempt that started never completed them.
            maybe_sent = is_maybe_sent(block_no in delivery.started, previous_outcomes_complete=False)
            try:
                changes, skipped = _changes(sending, entries, key, maybe_sent)
            except PROGRAMMING_ERRORS as err:  # a route transform's error, before anything is sent
                delivery.state, delivery.reason = "failed", _programming_error(err)
                return
            block = ChangeBlock(delivery.id, block_no, delivery.version.partition, delivery.kind, key, tuple(changes))
            if _attempt(sending, delivery, block):
                for entry in skipped:
                    piece = change_id(entry.key)
                    skip = _entry(
                        sending, delivery, block, Change(piece, "delete", entry.key, None, idem_key(key, piece))
                    )
                    sending.report.ledger.append(
                        replace(skip, status="skipped", reason="the destination skips deletes")
                    )
                break
        if delivery.state != "applying":
            return
    delivery.state = "applied"
    delivery.reason = None


def deliver_route(sending: Sending) -> None:
    """Works every waiting delivery of the route that may start, oldest first, slice by slice in order."""
    deliveries = sending.store.deliveries.get(sending.route_id, [])
    for at, delivery in enumerate(deliveries):
        if delivery.state != "waiting":
            continue
        earlier = [
            each.state
            for each in deliveries[:at]
            if (each.version.dataset, each.version.partition_key)
            == (delivery.version.dataset, delivery.version.partition_key)
        ]
        if may_start(earlier):
            _send(sending, delivery)
