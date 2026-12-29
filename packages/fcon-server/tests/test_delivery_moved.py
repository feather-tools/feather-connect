"""A moved record's delivery waits for its old slice (several-triggers, design decision 5; ADR 0061 point 4).

Order 1001's version 1 is in the slice of 18 October; version 2 moves it to the slice of 19
October. Each slice has its own line of deliveries, and the sender checks each block against what
the route holds before sending it; but two blocks in flight together pass that check both, so the
newer slice's delivery must wait for the older slice's earlier ones, or version 1 can land last.
"""

from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import pytest
from server_kit import Ledger, an_order

from fcon_server.delivery import ledger, operating, order, recording, resending, sending, starting
from fcon_server.delivery.operating import OperationRefusedError
from fcon_server.delivery.order import Started, WaitingBehind
from fcon_server.delivery.sending import Change
from fcon_server.store.transaction import Transaction

pytestmark = pytest.mark.database

NEXT_DAY = "2026-10-19"

type Destination = dict[str, Any]


def land(warehouse: Ledger, destination: Destination, attempt: Started, block: int, changes: list[Change]) -> None:
    """The destination takes the block's changes, then the sender records the block done."""
    for change in changes:
        destination[change.key] = change.fields["amount"]
    answers = [recording.Answer.to(change, "applied", dest_id=f"W-{change.key}") for change in changes]
    warehouse.run(lambda tx: recording.block_done(tx, attempt, block, answers))


type Taken = tuple[Started, list[tuple[int, list[Change]]]]


def take(warehouse: Ledger, delivery_id: UUID) -> Taken | None:
    """A sender starts the delivery and reads its blocks' changes, checked against what the route holds; None if it must wait."""
    if warehouse.read(delivery_id).state != "waiting":
        return None
    attempt = warehouse.start(delivery_id)
    if not isinstance(attempt, Started):
        return None

    def changes_of(tx: Transaction) -> list[tuple[int, list[Change]]]:
        blocks = sending.blocks_to_send(tx, attempt)
        return [(block.number, sending.block_changes(tx, attempt, block.number).changes) for block in blocks]

    return attempt, warehouse.run(changes_of)


def land_all(warehouse: Ledger, destination: Destination, taken: Taken | None) -> None:
    """The destination takes every block the sender read, then the sender finishes the delivery."""
    if taken is None:
        return
    attempt, blocks = taken
    for number, changes in blocks:
        land(warehouse, destination, attempt, number, changes)
    warehouse.run(lambda tx: recording.finish(tx, attempt))


def send_if_free(warehouse: Ledger, destination: Destination, delivery_id: UUID) -> None:
    """A sender's pass: sends the delivery whole and finishes it, unless it is done or must wait."""
    land_all(warehouse, destination, take(warehouse, delivery_id))


def test_a_moved_records_older_version_in_flight_from_its_old_slice_never_lands_last(warehouse: Ledger):
    destination: Destination = {}
    old_slice = warehouse.seal(an_order(1001))
    new_slice = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    in_flight = warehouse.started(old_slice)
    changes = warehouse.run(lambda tx: sending.block_changes(tx, in_flight, 0)).changes
    warehouse.run(lambda tx: sending.mark_block_started(tx, in_flight, 0))

    send_if_free(warehouse, destination, new_slice)  # while version 1's block is in flight
    land(warehouse, destination, in_flight, 0, changes)
    warehouse.run(lambda tx: recording.finish(tx, in_flight))
    send_if_free(warehouse, destination, new_slice)

    assert destination == {"1001": "12.00"}


def test_a_moved_records_delivery_waits_behind_a_failed_one_of_its_old_slice(warehouse: Ledger):
    old_slice = warehouse.seal(an_order(1001))
    new_slice = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    warehouse.move(old_slice, "applying", "failed")

    assert warehouse.start(new_slice) == WaitingBehind(old_slice, "failed")


def test_a_moved_records_delivery_starts_once_its_old_slices_earlier_one_is_done(warehouse: Ledger):
    old_slice = warehouse.seal(an_order(1001))
    new_slice = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    warehouse.move(old_slice, "skipped")

    assert isinstance(warehouse.start(new_slice), Started)


def test_a_later_delivery_of_the_old_slice_applying_does_not_hold_up_a_moved_records_delivery(warehouse: Ledger):
    """Only an earlier one counts in a slice moved from, so two deliveries never wait for each other."""
    old_slice = warehouse.seal(an_order(1001))
    new_slice = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    later_in_old_slice = warehouse.seal(an_order(1002))
    warehouse.apply(old_slice)
    warehouse.started(later_in_old_slice)

    assert isinstance(warehouse.start(new_slice), Started)


def test_a_record_that_did_not_move_waits_for_no_other_slice(warehouse: Ledger):
    warehouse.started(warehouse.seal(an_order(1001)))
    other_slice = warehouse.seal(an_order(1002, day=NEXT_DAY))

    assert isinstance(warehouse.start(other_slice), Started)


def test_a_replay_of_the_old_slice_never_lands_after_the_moved_records_newer_version_in_flight(warehouse: Ledger):
    """The wait works both ways: a replay of the old slice made while the new slice sends waits for it."""
    destination: Destination = {}
    old_slice = warehouse.seal(an_order(1001))
    new_slice = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    send_if_free(warehouse, destination, old_slice)
    in_flight = warehouse.started(new_slice)
    changes = warehouse.run(lambda tx: sending.block_changes(tx, in_flight, 0)).changes
    warehouse.run(lambda tx: sending.mark_block_started(tx, in_flight, 0))
    replayed = warehouse.run(lambda tx: operating.replay(tx, old_slice, "the warehouse lost it"))

    replay = take(warehouse, replayed)  # while version 2's block is in flight
    land(warehouse, destination, in_flight, 0, changes)
    warehouse.run(lambda tx: recording.finish(tx, in_flight))
    land_all(warehouse, destination, replay)
    send_if_free(warehouse, destination, replayed)

    assert destination == {"1001": "12.00"}


def test_a_replay_of_the_old_slice_waits_behind_the_moved_records_delivery_applying(warehouse: Ledger):
    old_slice = warehouse.seal(an_order(1001))
    new_slice = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    warehouse.apply(old_slice)
    warehouse.started(new_slice)
    replayed = warehouse.run(lambda tx: operating.replay(tx, old_slice, "the warehouse lost it"))

    assert warehouse.start(replayed) == WaitingBehind(new_slice, "applying")


def test_of_two_applying_at_once_in_a_slice_and_the_slice_its_records_moved_from_only_the_later_waits(
    warehouse: Ledger,
):
    """As two could be once started side by side before the wait went both ways: never each behind the other."""
    old_slice = warehouse.seal(an_order(1001))
    new_slice = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    warehouse.move(old_slice, "applying")
    warehouse.move(new_slice, "applying")

    def waits(delivery_id: UUID) -> WaitingBehind | None:
        return warehouse.run(lambda tx: order.waits_behind(tx, ledger.read(tx, delivery_id)))

    assert (waits(old_slice), waits(new_slice)) == (None, WaitingBehind(old_slice, "applying"))


def test_a_later_version_in_the_new_slice_never_lands_before_the_old_slices_copy_in_flight_when_a_skip_is_asked(
    warehouse: Ledger,
):
    """Skipping the move would let the next version of the new slice start with no move to wait for."""
    destination: Destination = {}
    old_slice = warehouse.seal(an_order(1001))
    moved = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    in_flight = warehouse.started(old_slice)
    changes = warehouse.run(lambda tx: sending.block_changes(tx, in_flight, 0)).changes
    warehouse.run(lambda tx: sending.mark_block_started(tx, in_flight, 0))
    with suppress(OperationRefusedError):
        warehouse.run(lambda tx: operating.skip(tx, moved, "sent by hand"))
    later = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="13.00"))

    send_if_free(warehouse, destination, later)  # while version 1's block is in flight
    land(warehouse, destination, in_flight, 0, changes)
    warehouse.run(lambda tx: recording.finish(tx, in_flight))
    for each in (moved, later):
        send_if_free(warehouse, destination, each)

    assert destination == {"1001": "13.00"}


def test_a_moved_records_delivery_waiting_for_its_old_slice_is_not_skipped_saying_what_it_waits_for(warehouse: Ledger):
    old_slice = warehouse.seal(an_order(1001))
    moved = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    warehouse.started(old_slice)

    with pytest.raises(OperationRefusedError) as refused:
        warehouse.run(lambda tx: operating.skip(tx, moved, "sent by hand"))

    assert str(refused.value) == (
        f"delivery {moved} waits for delivery {old_slice}, applying in another slice:"
        " skip it once that one is done, so an older copy never lands last"
    )


def test_a_replay_of_the_old_slice_never_lands_after_a_later_version_in_the_new_slice_once_the_move_was_skipped(
    warehouse: Ledger,
):
    """The later version names no move, so only the replay's own wait keeps the two apart."""
    destination: Destination = {}
    old_slice = warehouse.seal(an_order(1001))
    send_if_free(warehouse, destination, old_slice)
    moved = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    warehouse.run(lambda tx: operating.skip(tx, moved, "sent by hand"))
    later = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="13.00"))
    in_flight = warehouse.started(later)
    changes = warehouse.run(lambda tx: sending.block_changes(tx, in_flight, 0)).changes
    warehouse.run(lambda tx: sending.mark_block_started(tx, in_flight, 0))
    replayed = warehouse.run(lambda tx: operating.replay(tx, old_slice, "the warehouse lost it"))

    replay = take(warehouse, replayed)  # while version 3's block is in flight
    land(warehouse, destination, in_flight, 0, changes)
    warehouse.run(lambda tx: recording.finish(tx, in_flight))
    land_all(warehouse, destination, replay)
    send_if_free(warehouse, destination, replayed)

    assert destination == {"1001": "13.00"}


def test_a_delivery_waits_behind_a_replay_applying_in_another_slice(warehouse: Ledger):
    """A replay is rare: while one sends, the route's other slices wait for it, and it for them."""
    old_slice = warehouse.seal(an_order(1001))
    warehouse.apply(old_slice)
    other = warehouse.seal(an_order(1002, day=NEXT_DAY))
    replayed = warehouse.run(lambda tx: operating.replay(tx, old_slice, "the warehouse lost it"))
    warehouse.started(replayed)

    assert warehouse.start(other) == WaitingBehind(replayed, "applying")


@dataclass(frozen=True)
class SetAside:
    id: UUID


def set_aside_by_the_destination(warehouse: Ledger, delivery_id: UUID) -> UUID:
    """The destination refuses the delivery's records, so each is set aside; gives the set-aside record."""
    attempt = warehouse.started(delivery_id)

    def refuse(tx: Transaction) -> None:
        for block in sending.blocks_to_send(tx, attempt):
            changes = sending.block_changes(tx, attempt, block.number).changes
            answers = [recording.Answer.to(change, "refused", reason="unknown product") for change in changes]
            recording.block_done(tx, attempt, block.number, answers)
        recording.finish(tx, attempt)

    warehouse.run(refuse)
    found = warehouse.run(
        lambda tx: tx.fetch_one(
            SetAside,
            "SELECT id FROM fcon.set_aside_record WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s",
            {"id": delivery_id},
        )
    )
    assert found is not None
    return found.id


def test_a_set_aside_record_sent_again_never_lands_after_a_later_version_in_the_new_slice_once_the_move_was_skipped(
    warehouse: Ledger,
):
    """A resend sends an older copy out of line, as a replay does, so it waits the same way."""
    destination: Destination = {}
    old_slice = warehouse.seal(an_order(1001))
    set_aside = set_aside_by_the_destination(warehouse, old_slice)
    moved = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    warehouse.run(lambda tx: operating.skip(tx, moved, "sent by hand"))
    later = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="13.00"))
    in_flight = warehouse.started(later)
    changes = warehouse.run(lambda tx: sending.block_changes(tx, in_flight, 0)).changes
    warehouse.run(lambda tx: sending.mark_block_started(tx, in_flight, 0))
    released = warehouse.run(lambda tx: resending.resend(tx, set_aside))

    resent = take(warehouse, released)  # while version 3's block is in flight
    land(warehouse, destination, in_flight, 0, changes)
    warehouse.run(lambda tx: recording.finish(tx, in_flight))
    land_all(warehouse, destination, resent)
    send_if_free(warehouse, destination, released)

    assert destination == {"1001": "13.00"}


# -- a delivery of a slice's state has no version's moves: it waits for an older copy in flight elsewhere --


def in_flight(warehouse: Ledger, delivery_id: UUID) -> tuple[Started, list[Change]]:
    """The delivery started, its first block's changes read and that block marked started: in flight."""
    attempt = warehouse.started(delivery_id)
    changes = warehouse.run(lambda tx: sending.block_changes(tx, attempt, 0)).changes
    warehouse.run(lambda tx: sending.mark_block_started(tx, attempt, 0))
    return attempt, changes


def newest_of_slice(warehouse: Ledger, kind: str) -> UUID:
    """The route's newest delivery of the kind."""
    found = warehouse.run(
        lambda tx: tx.fetch_one(
            SetAside,
            "SELECT id FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s"
            " AND kind = %(kind)s ORDER BY commit_number DESC, id DESC LIMIT 1",
            {"route_id": warehouse.route_id, "kind": kind},
        )
    )
    assert found is not None
    return found.id


def test_a_restarted_routes_state_of_the_new_slice_never_lands_before_the_old_slices_copy_in_flight(
    warehouse: Ledger,
):
    destination: Destination = {}
    old_slice = warehouse.seal(an_order(1001))
    warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    attempt, changes = in_flight(warehouse, old_slice)
    warehouse.run(lambda tx: starting.start_route(tx, warehouse.route_id, "restarted"))
    new_state = newest_of_slice(warehouse, "starting")

    send_if_free(warehouse, destination, new_state)  # while version 1's block is in flight
    land(warehouse, destination, attempt, 0, changes)
    warehouse.run(lambda tx: recording.finish(tx, attempt))
    send_if_free(warehouse, destination, new_state)

    assert destination["1001"] == "12.00"


def test_a_state_superseding_the_moved_records_failed_delivery_never_lands_before_the_old_slices_copy_in_flight(
    warehouse: Ledger, set_setting: Callable[..., None]
):
    set_setting(warehouse.tenant, warehouse.route_id, "supersede-automatically", "on")
    destination: Destination = {}
    old_slice = warehouse.seal(an_order(1001))
    moved = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    attempt, changes = in_flight(warehouse, old_slice)
    warehouse.run(lambda tx: recording.fail_unstarted(tx, moved, "sign-in failed"))
    superseding = warehouse.seal(
        an_order(1001, day=NEXT_DAY, amount="12.00"), an_order(1002, day=NEXT_DAY), slices=[{"day": NEXT_DAY}]
    )

    send_if_free(warehouse, destination, superseding)  # while version 1's block is in flight
    land(warehouse, destination, attempt, 0, changes)
    warehouse.run(lambda tx: recording.finish(tx, attempt))
    send_if_free(warehouse, destination, superseding)

    assert destination["1001"] == "12.00"


def test_a_later_delivery_of_the_new_slice_never_lands_before_the_old_slices_copy_once_the_move_was_superseded(
    warehouse: Ledger, set_setting: Callable[..., None]
):
    """The superseded move no longer holds the new slice's line, so what it waited for passes to those after it."""
    set_setting(warehouse.tenant, warehouse.route_id, "supersede-automatically", "on")
    destination: Destination = {}
    old_slice = warehouse.seal(an_order(1001))
    moved = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    attempt, changes = in_flight(warehouse, old_slice)
    warehouse.run(lambda tx: recording.fail_unstarted(tx, moved, "sign-in failed"))
    later = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="14.00"))
    warehouse.seal(
        an_order(1001, day=NEXT_DAY, amount="14.00"), an_order(1002, day=NEXT_DAY), slices=[{"day": NEXT_DAY}]
    )  # supersedes the failed move

    send_if_free(warehouse, destination, later)  # while version 1's block is in flight
    land(warehouse, destination, attempt, 0, changes)
    warehouse.run(lambda tx: recording.finish(tx, attempt))
    send_if_free(warehouse, destination, later)

    assert destination["1001"] == "14.00"


def test_a_replay_waiting_for_another_slice_gets_its_turn_before_later_deliveries_of_the_route(warehouse: Ledger):
    """Else new deliveries in other slices could keep one applying and the replay wait forever (convention 19)."""
    old_slice = warehouse.seal(an_order(1001))
    warehouse.apply(old_slice)
    busy = warehouse.seal(an_order(1002, day=NEXT_DAY))
    warehouse.started(busy)
    replayed = warehouse.run(lambda tx: operating.replay(tx, old_slice, "the warehouse lost it"))
    assert warehouse.start(replayed) == WaitingBehind(busy, "applying")
    later = warehouse.seal(an_order(1003, day="2026-10-20"))

    assert warehouse.start(later) == WaitingBehind(replayed, "waiting")
