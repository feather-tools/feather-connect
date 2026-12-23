"""Delivering sealed versions to a route: keys, `find()`, `write`, outcomes, retries and crashes (#49 points 3 and 6; #42 point 4).

Each new version gets a delivery per route. A route's deliveries go strictly in order within a
slice: one waits while an earlier one of its slice is not done (`fcon_sdk.core.order.may_start`).
A delivery sends its version's sealed blocks one to one (a `replace_slice` route gets the slice's
complete records instead, pinned when the delivery is made). The route's approval gate (`gate`)
gives what of a block goes now, each piece as the route's transforms made it, with the idempotency
key of its delivery, block and `change_id`; what waits for a person stays in the store.
`maybe_sent`, the `find()` calls and a missing outcome follow `fcon_sdk.core.sending`. `Retry` and other errors are passing:
the engine waits on its clock and tries again, up to the policy's tries; `Fail` and a programming
error fail the delivery at once; a crash (`Killed`) spends no try, and three fail the delivery.
"""

import traceback
from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import timedelta
from functools import partial

from fcon_sdk.changes import Change, ChangeBlock, Fail, Outcome, Outcomes, Retry
from fcon_sdk.core.keys import block_key, change_id, idem_key
from fcon_sdk.core.order import may_start
from fcon_sdk.core.sending import find_before_write, is_maybe_sent, outcomes_or_retry
from fcon_sdk.declarations import Route
from fcon_sdk.engine.approved import Approved
from fcon_sdk.engine.context import Killed
from fcon_sdk.engine.gate import Gate
from fcon_sdk.engine.known import CannotReadError
from fcon_sdk.engine.results import LedgerEntry, SetAside
from fcon_sdk.engine.route_work import Sending, ToSend
from fcon_sdk.engine.store import Delivery, Entry, RouteId, Store, Version

PROGRAMMING_ERRORS = (TypeError, KeyError, AttributeError, NameError)  # lasting errors of the block (#49 round 2)
CRASHES_THAT_FAIL = 3  # host crashes caused by the task before it fails (#42 point 6)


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
        if outcome.status == "refused":
            reason = outcome.reason or "refused by the destination"
            sending.report.set_aside.append(SetAside(change.key, reason, sending.route_id[1]))
        else:
            _cross_reference(sending, change, outcome.dest_id)
            _take(sending, delivery, change)


def _cross_reference(sending: Sending, change: Change, dest_id: str | None) -> None:
    """Keeps which pieces the destination has of the change's record, as a later delete needs: the id it gave, if any."""
    pieces = sending.store.pieces(sending.route_id, change.key)
    if change.op == "delete":
        pieces.pop(change.change_id, None)
    else:
        pieces[change.change_id] = dest_id or pieces.get(change.change_id)


def _take(sending: Sending, delivery: Delivery, change: Change) -> None:
    """Keeps that the destination took the change: for the run's report, and as what it has now."""
    sending.report.received.append(change)
    sending.store.took(delivery, change)


def _end_attempt(sending: Sending, delivery: Delivery, block: ChangeBlock, reason: str, *, failed: bool) -> None:
    """Ends an attempt that gave no outcome: every change unanswered, and the delivery failed when `failed`."""
    delivery.reason = reason
    if failed:
        delivery.state = "failed"
    sending.report.ledger += [_entry(sending, delivery, block, change) for change in block.changes]


def _passing(sending: Sending, delivery: Delivery, block: ChangeBlock, reason: str, asked: timedelta | None) -> None:
    """A passing error: spends a try, then waits on the clock, or fails the delivery after the last try."""
    delivery.tries += 1
    last = delivery.tries >= sending.retry.tries
    _end_attempt(
        sending, delivery, block, f"gave up after {delivery.tries} tries: {reason}" if last else reason, failed=last
    )
    if not last:
        sending.clock.wait(sending.retry.wait(delivery.tries, asked))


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


def _asked[T](sending: Sending, delivery: Delivery, ask: Callable[[], T]) -> T | None:
    """What the approval gate answers, asked again while the destination can't be read; None once the delivery has failed.

    An error of the route's transforms or preconditions fails it at once, before anything is sent.
    """
    while delivery.state == "applying":
        try:
            return ask()
        except PROGRAMMING_ERRORS as err:
            delivery.state, delivery.reason = "failed", _programming_error(err)
        except CannotReadError as err:
            nothing = ChangeBlock(delivery.id, 0, delivery.version.partition, delivery.kind, delivery.id, ())
            _passing(sending, delivery, nothing, err.reason, err.after)
    return None


def _send(sending: Sending, delivery: Delivery) -> None:
    """Sends what of each block need not wait for a person, in turn, unless the delivery waits as a whole."""
    delivery.state = "applying"
    gate = Gate(sending, delivery) if delivery.kept is None else Approved(sending, delivery, delivery.kept)
    if _asked(sending, delivery, gate.waits_whole) is not False:
        return
    for block_no in range(gate.block_count):
        to_send = _asked(sending, delivery, partial(gate.block, block_no))
        if to_send is None or not _send_block(sending, delivery, block_no, to_send):
            return
    sending.store.applied(delivery)


def _send_block(sending: Sending, delivery: Delivery, block_no: int, to_send: ToSend) -> bool:
    """Sends one block, retrying it until its outcomes are recorded; false when the delivery failed instead."""
    key = block_key(delivery.id, block_no)
    while delivery.state == "applying":
        # A block's outcomes end its attempts, so an earlier attempt that started never completed them.
        maybe_sent = is_maybe_sent(block_no in delivery.started, previous_outcomes_complete=False)
        changes = tuple(replace(piece, maybe_sent=maybe_sent) for piece in to_send.pieces)
        block = ChangeBlock(delivery.id, block_no, delivery.version.partition, delivery.kind, key, changes)
        if _attempt(sending, delivery, block):
            sending.report.ledger += [_skipped(sending, delivery, block, each) for each in to_send.undeleted]
            for each in to_send.already_there:
                entry = _entry(sending, delivery, block, each)
                sending.report.ledger.append(replace(entry, status="already_current"))
                _cross_reference(sending, each, dest_id=None)
                sending.store.took(delivery, each)
            return True
    return False


def _skipped(sending: Sending, delivery: Delivery, block: ChangeBlock, key: str) -> LedgerEntry:
    """The ledger entry of a delete the destination skips."""
    piece = change_id(key)
    entry = _entry(sending, delivery, block, Change(piece, "delete", key, None, idem_key(block.block_key, piece)))
    return replace(entry, status="skipped", reason="the destination skips deletes")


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
