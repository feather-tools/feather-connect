"""A route whose records can move between slices applies one slice at a time (several-triggers, decision 5; ADR 0061).

Order 1001's version 1 is in the slice of 18 October; version 2 moves it to the slice of 19
October. Each slice has its own line of deliveries, and the sender checks each block against what
the route holds before sending it; but two blocks in flight together pass that check both, so
version 1 could land last. With one slice applying at a time no older copy is ever in flight
beside a newer one, and the check leaves out an older copy sent after a newer one. The fault tests
below keep the shapes five review rounds found (moves, replays, resends, restarts, supersedes,
skips, chains of moves, a supersede committed while a start reads), all closed by that one rule.
"""

from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb
from server_kit import Ledger, a_catalog, an_order

from fcon_sdk.core.partitions import Field, Scheme
from fcon_server.api import runs
from fcon_server.api.environment import Environment
from fcon_server.data.reading import start_read
from fcon_server.data.versions import Dataset
from fcon_server.delivery import ledger, operating, order, recording, resending, sending, starting
from fcon_server.delivery.operating import OperationRefusedError
from fcon_server.delivery.order import Started, WaitingBehind
from fcon_server.delivery.sending import Change
from fcon_server.engine.errors import StateMoveError
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Caller, Role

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


def send_all(warehouse: Ledger, destination: Destination) -> None:
    """Senders' passes over the route, oldest first, until none can send any more."""
    sent = True
    while sent:
        sent = False
        for delivery_id in warehouse.run(lambda tx: order.startable(tx, warehouse.route_id)):
            taken = take(warehouse, delivery_id)
            land_all(warehouse, destination, taken)
            sent = sent or taken is not None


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


def test_a_failed_delivery_of_the_old_slice_holds_up_no_other_slice_and_once_retried_leaves_the_newer_copy(
    warehouse: Ledger,
):
    """A failure stops its own slice only: the destination's check leaves out an older copy sent after a newer one."""
    destination: Destination = {}
    old_slice = warehouse.seal(an_order(1001))
    new_slice = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    warehouse.move(old_slice, "applying", "failed")

    send_if_free(warehouse, destination, new_slice)
    warehouse.run(lambda tx: operating.retry(tx, old_slice))
    send_if_free(warehouse, destination, old_slice)

    assert destination == {"1001": "12.00"}


def test_a_moved_records_delivery_starts_once_its_old_slices_earlier_one_is_done(warehouse: Ledger):
    old_slice = warehouse.seal(an_order(1001))
    new_slice = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    warehouse.move(old_slice, "skipped")

    assert isinstance(warehouse.start(new_slice), Started)


def test_a_delivery_of_another_slice_applying_holds_up_a_moved_records_delivery(warehouse: Ledger):
    """On a route whose records can move between slices, one slice applies at a time."""
    warehouse.apply(warehouse.seal(an_order(1001)))
    in_old_slice = warehouse.seal(an_order(1002))
    warehouse.started(in_old_slice)
    new_slice = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))

    assert warehouse.start(new_slice) == WaitingBehind(in_old_slice, "applying")


def tasks_of(warehouse: Ledger, delivery_id: UUID) -> list[UUID]:
    found = warehouse.run(
        lambda tx: tx.fetch_all(
            TaskRow,
            "SELECT id, row_version FROM fcon.task WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s",
            {"id": delivery_id},
        )
    )
    return [each.id for each in found]


def test_a_delivery_left_applying_by_a_task_the_sweeper_failed_holds_up_only_its_own_slice(
    warehouse: Ledger, force_task: Callable[..., None]
):
    """Its workers died three times with no recorded end; nothing sends it, so another slice goes on (#207 round 8)."""
    stranded = warehouse.seal(an_order(1001))
    other = warehouse.seal(an_order(1002, day=NEXT_DAY))
    warehouse.started(stranded)
    for task_id in tasks_of(warehouse, stranded):
        force_task(warehouse.tenant, task_id, state="failed")

    assert isinstance(warehouse.start(other), Started)


def test_a_delivery_left_applying_holds_up_another_slice_again_once_its_task_is_retried(
    warehouse: Ledger, force_task: Callable[..., None]
):
    stranded = warehouse.seal(an_order(1001))
    other = warehouse.seal(an_order(1002, day=NEXT_DAY))
    warehouse.started(stranded)
    [task_id] = tasks_of(warehouse, stranded)
    force_task(warehouse.tenant, task_id, state="failed")
    force_task(warehouse.tenant, task_id, state="queued")

    assert warehouse.start(other) == WaitingBehind(stranded, "applying")


def test_a_delivery_waits_while_another_slice_of_its_route_applies_even_with_no_record_moved(warehouse: Ledger):
    """Whatever made it, an older copy is never in flight beside a newer one: no need to know what moved."""
    applying = warehouse.seal(an_order(1001))
    warehouse.started(applying)
    other_slice = warehouse.seal(an_order(1002, day=NEXT_DAY))

    assert warehouse.start(other_slice) == WaitingBehind(applying, "applying")


def test_a_route_of_a_dataset_split_by_key_hash_sends_its_slices_side_by_side(warehouse: Ledger):
    """A record never changes slice there."""
    by_hash = Scheme((Field("bucket", "bucket", "", 4),))
    with warehouse.store.transaction(warehouse.tenant) as tx:
        tx.execute(
            "UPDATE fcon.catalog_definition SET definition = jsonb_set(definition, '{partition}', %(partition)s)"
            " WHERE tenant_id = %(tenant_id)s AND entry_id = %(id)s",
            {"partition": Jsonb([asdict(each) for each in by_hash.fields]), "id": warehouse.dataset_id},
        )
    read = start_read(warehouse.store, warehouse.tenant, Dataset(warehouse.dataset_id, "order_id", by_hash))
    read.add([an_order(number) for number in range(1001, 1009)])
    read.seal()
    first, *others = warehouse.deliveries()
    other = next(each for each in others if warehouse.read(each).partition_id != warehouse.read(first).partition_id)
    warehouse.started(first)

    assert isinstance(warehouse.start(other), Started)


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


def written_then_answer_lost(warehouse: Ledger, destination: Destination, delivery_id: UUID) -> None:
    """The destination takes the delivery's changes, but its answer never comes: the delivery fails, nothing recorded."""
    taken = take(warehouse, delivery_id)
    assert taken is not None
    attempt, blocks = taken
    for _, changes in blocks:
        for change in changes:
            destination[change.key] = change.fields["amount"]
    warehouse.run(lambda tx: recording.fail(tx, attempt, "lasting", "the connection dropped"))


def test_a_replay_of_the_old_slice_is_refused_while_a_newer_delivery_of_another_slice_failed_after_it_may_have_written(
    warehouse: Ledger,
):
    """Its write is not in the route's cross-references, so the check could not leave the older copy out (#207 round 8)."""
    destination: Destination = {}
    old_slice = warehouse.seal(an_order(1001))
    new_slice = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    send_if_free(warehouse, destination, old_slice)
    written_then_answer_lost(warehouse, destination, new_slice)

    with pytest.raises(OperationRefusedError, match="may have written"):
        warehouse.run(lambda tx: operating.replay(tx, old_slice, "the warehouse lost it"))
    assert destination == {"1001": "12.00"}


def test_a_replay_is_refused_while_a_newer_delivery_of_its_slice_failed_after_it_may_have_written(warehouse: Ledger):
    destination: Destination = {}
    first = warehouse.seal(an_order(1001))
    second = warehouse.seal(an_order(1001, amount="12.00"))
    send_if_free(warehouse, destination, first)
    written_then_answer_lost(warehouse, destination, second)

    with pytest.raises(OperationRefusedError, match="may have written"):
        warehouse.run(lambda tx: operating.replay(tx, first, "the warehouse lost it"))


def test_a_retry_of_the_old_slice_is_refused_while_a_newer_delivery_of_another_slice_failed_after_it_may_have_written(
    warehouse: Ledger,
):
    """The same shape through a retry: retry the newer one first, and the older copy is then left out (#207 round 8)."""
    destination: Destination = {}
    old_slice = warehouse.seal(an_order(1001))
    new_slice = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    attempt = warehouse.started(old_slice)
    warehouse.run(lambda tx: recording.fail(tx, attempt, "lasting", "the warehouse is down"))
    written_then_answer_lost(warehouse, destination, new_slice)

    with pytest.raises(OperationRefusedError, match="may have written"):
        warehouse.run(lambda tx: operating.retry(tx, old_slice))
    warehouse.run(lambda tx: operating.retry(tx, new_slice))
    send_all(warehouse, destination)
    warehouse.run(lambda tx: operating.retry(tx, old_slice))
    send_all(warehouse, destination)

    assert destination == {"1001": "12.00"}


@dataclass(frozen=True)
class TaskRow:
    id: UUID
    row_version: int


def test_a_retry_of_the_old_slices_task_is_refused_too_while_a_newer_delivery_of_another_slice_may_have_written(
    warehouse: Ledger, force_task: Callable[..., None]
):
    """An operator's retry of the failed task, as the run's page and `fcon retry` ask, is the same move (#207 round 8)."""
    destination: Destination = {}
    old_slice = warehouse.seal(an_order(1001))
    new_slice = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    attempt = warehouse.started(old_slice)
    warehouse.run(lambda tx: recording.fail(tx, attempt, "lasting", "the warehouse is down"))
    written_then_answer_lost(warehouse, destination, new_slice)
    task = warehouse.run(
        lambda tx: tx.fetch_one(
            TaskRow,
            "SELECT id, row_version FROM fcon.task WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s",
            {"id": old_slice},
        )
    )
    assert task is not None
    force_task(warehouse.tenant, task.id, state="failed")
    row_version = warehouse.run(
        lambda tx: tx.fetch_one(
            TaskRow,
            "SELECT id, row_version FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": task.id},
        )
    )
    assert row_version is not None

    with pytest.raises(StateMoveError, match="may have written"):
        runs.retry(
            warehouse.store,
            Caller(warehouse.tenant, Role.OPERATOR),
            Environment("staging"),
            task.id,
            row_version.row_version,
        )


def test_a_replay_of_the_old_slice_goes_once_the_newer_delivery_that_failed_is_skipped(warehouse: Ledger):
    """The operator checked the destination and skipped it: the replay is theirs to ask."""
    destination: Destination = {}
    old_slice = warehouse.seal(an_order(1001))
    new_slice = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    send_if_free(warehouse, destination, old_slice)
    written_then_answer_lost(warehouse, destination, new_slice)
    warehouse.run(lambda tx: operating.skip(tx, new_slice, "checked: the warehouse has none of it"))

    assert warehouse.run(lambda tx: operating.replay(tx, old_slice, "the warehouse lost it")) is not None


def test_of_two_applying_at_once_in_a_slice_and_the_slice_its_records_moved_from_only_the_earlier_waits(
    warehouse: Ledger,
):
    """As two could be once started side by side before slices applied one at a time: never each behind the other.

    Neither is live, so the earlier resumes after the later: the newer copy lands last (round 9's rule).
    """
    old_slice = warehouse.seal(an_order(1001))
    new_slice = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    warehouse.move(old_slice, "applying")
    warehouse.move(new_slice, "applying")

    def waits(delivery_id: UUID) -> WaitingBehind | None:
        return warehouse.run(lambda tx: order.waits_behind(tx, ledger.read(tx, delivery_id)))

    assert (waits(old_slice), waits(new_slice)) == (WaitingBehind(new_slice, "applying"), None)


def test_a_later_version_in_the_new_slice_never_lands_before_the_old_slices_copy_in_flight_when_a_skip_is_asked(
    warehouse: Ledger,
):
    """The next version of the new slice still waits for the slice applying, the move skipped or not."""
    destination: Destination = {}
    old_slice = warehouse.seal(an_order(1001))
    moved = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    in_flight = warehouse.started(old_slice)
    changes = warehouse.run(lambda tx: sending.block_changes(tx, in_flight, 0)).changes
    warehouse.run(lambda tx: sending.mark_block_started(tx, in_flight, 0))
    warehouse.run(lambda tx: operating.skip(tx, moved, "sent by hand"))
    later = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="13.00"))

    send_if_free(warehouse, destination, later)  # while version 1's block is in flight
    land(warehouse, destination, in_flight, 0, changes)
    warehouse.run(lambda tx: recording.finish(tx, in_flight))
    for each in (moved, later):
        send_if_free(warehouse, destination, each)

    assert destination == {"1001": "13.00"}


def test_a_moved_records_delivery_skipped_while_its_old_slice_applies_lets_no_later_one_go_beside_it(
    warehouse: Ledger,
):
    """A skip needs no refusal: the next delivery of the new slice still waits for the slice applying."""
    old_slice = warehouse.seal(an_order(1001))
    moved = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    later = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="14.00"))
    warehouse.started(old_slice)

    warehouse.run(lambda tx: operating.skip(tx, moved, "sent by hand"))

    assert warehouse.start(later) == WaitingBehind(old_slice, "applying")


def test_a_replay_of_the_old_slice_never_lands_after_a_later_version_in_the_new_slice_once_the_move_was_skipped(
    warehouse: Ledger,
):
    """The replay, of an older copy, waits while the later version's slice applies."""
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
    """While it sends, the route's other slices wait for it, as for any delivery."""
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
    """A resend sends an older copy, as a replay does: it waits while another slice applies."""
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


# -- a delivery of a slice's state names no move: it waits for an older copy in flight elsewhere all the same --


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
    send_all(warehouse, destination)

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
    """The superseded move no longer holds the new slice's line; the slice applying in flight still does."""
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


def test_a_delivery_waiting_for_another_slice_gets_its_turn_before_later_deliveries_of_the_route(warehouse: Ledger):
    """The earliest that can go goes first: else a busy slice could keep a replay waiting forever (convention 19)."""
    old_slice = warehouse.seal(an_order(1001))
    warehouse.apply(old_slice)
    busy = warehouse.seal(an_order(1002, day=NEXT_DAY))
    warehouse.started(busy)
    replayed = warehouse.run(lambda tx: operating.replay(tx, old_slice, "the warehouse lost it"))
    assert warehouse.start(replayed) == WaitingBehind(busy, "applying")
    later = warehouse.seal(an_order(1003, day="2026-10-20"))

    assert warehouse.start(later) == WaitingBehind(replayed, "waiting")


# -- chains of moves, supersedes and failures before a start (#207 rounds 4-5): one slice at a time closes them --

THIRD_DAY = "2026-10-20"
FOURTH_DAY = "2026-10-21"


def supersede_on(warehouse: Ledger, set_setting: Callable[..., None]) -> None:
    set_setting(warehouse.tenant, warehouse.route_id, "supersede-automatically", "on")


def failed_before_start(warehouse: Ledger, delivery_id: UUID) -> None:
    """Its sign-in failed, before its start could see what it waits for."""
    warehouse.run(lambda tx: recording.fail_unstarted(tx, delivery_id, "sign-in failed"))


def superseded_by_a_complete_read(warehouse: Ledger, day: str, *records: dict[str, object]) -> UUID:
    """A complete read of the day's slice, another record changed: its delivery supersedes the slice's failed ones."""
    return warehouse.seal(*records, an_order(2002, day=day), slices=[{"day": day}])


def lands_last(warehouse: Ledger, later: UUID, attempt: Started, changes: list[Change]) -> Destination:
    """The later delivery tried while version 1's block is in flight, then version 1 landed, then the later one again."""
    destination: Destination = {}
    send_if_free(warehouse, destination, later)
    land(warehouse, destination, attempt, 0, changes)
    warehouse.run(lambda tx: recording.finish(tx, attempt))
    send_if_free(warehouse, destination, later)
    return destination


def test_a_second_move_from_a_slice_whose_move_was_superseded_waits_for_the_first_slice(
    warehouse: Ledger, set_setting: Callable[..., None]
):
    supersede_on(warehouse, set_setting)
    attempt, changes = in_flight(warehouse, warehouse.seal(an_order(1001)))
    first_move = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    failed_before_start(warehouse, first_move)
    second_move = warehouse.seal(an_order(1001, day=THIRD_DAY, amount="14.00"))
    superseded_by_a_complete_read(warehouse, NEXT_DAY)

    assert lands_last(warehouse, second_move, attempt, changes)["1001"] == "14.00"


def test_a_third_move_waits_for_the_first_slice_through_two_superseded_moves(
    warehouse: Ledger, set_setting: Callable[..., None]
):
    supersede_on(warehouse, set_setting)
    attempt, changes = in_flight(warehouse, warehouse.seal(an_order(1001)))
    first_move = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    failed_before_start(warehouse, first_move)
    second_move = warehouse.seal(an_order(1001, day=THIRD_DAY, amount="13.00"))
    failed_before_start(warehouse, second_move)
    third_move = warehouse.seal(an_order(1001, day=FOURTH_DAY, amount="14.00"))
    superseded_by_a_complete_read(warehouse, NEXT_DAY)
    superseded_by_a_complete_read(warehouse, THIRD_DAY)

    assert lands_last(warehouse, third_move, attempt, changes)["1001"] == "14.00"


def test_a_later_delivery_whose_slices_failed_move_is_superseded_while_it_starts_waits_for_the_old_slice(
    warehouse: Ledger, set_setting: Callable[..., None], monkeypatch: pytest.MonkeyPatch
):
    """The supersede commits between the start's first read and its locks: the start waits for the slice applying."""
    supersede_on(warehouse, set_setting)
    attempt, changes = in_flight(warehouse, warehouse.seal(an_order(1001)))
    moved = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    failed_before_start(warehouse, moved)
    later = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="14.00"))
    locking = order.lock_slices
    superseded: list[UUID] = []

    def supersede_first(tx: Transaction, slices: Any) -> None:
        if not superseded:  # on another connection, committed before this start takes its locks
            superseded.append(superseded_by_a_complete_read(warehouse, NEXT_DAY))
        locking(tx, slices)

    monkeypatch.setattr(order, "lock_slices", supersede_first)
    destination: Destination = {}
    send_if_free(warehouse, destination, later)
    monkeypatch.setattr(order, "lock_slices", locking)
    land(warehouse, destination, attempt, 0, changes)
    warehouse.run(lambda tx: recording.finish(tx, attempt))
    send_if_free(warehouse, destination, later)

    assert (bool(superseded), destination["1001"]) == (True, "14.00")


def test_a_move_after_a_superseded_move_waits_for_the_first_slice_applying_a_later_delivery(
    warehouse: Ledger, set_setting: Callable[..., None]
):
    """One slice applies at a time, whatever was superseded before."""
    supersede_on(warehouse, set_setting)
    first = warehouse.seal(an_order(1001))
    first_move = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    failed_before_start(warehouse, first_move)
    superseding = superseded_by_a_complete_read(warehouse, NEXT_DAY, an_order(1001, day=NEXT_DAY, amount="12.00"))
    warehouse.apply(first)
    warehouse.apply(superseding)
    in_first_slice = warehouse.seal(an_order(1003))
    warehouse.started(in_first_slice)
    second_move = warehouse.seal(an_order(1001, day=THIRD_DAY, amount="14.00"))

    assert warehouse.start(second_move) == WaitingBehind(in_first_slice, "applying")


def test_a_failed_replay_holds_up_no_other_slice(warehouse: Ledger):
    """It waits for a person, so its slice stops; the route's other slices go on (convention 19)."""
    first = warehouse.seal(an_order(1001))
    warehouse.apply(first)
    moved = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    warehouse.apply(moved)
    first_again = warehouse.run(lambda tx: operating.replay(tx, first, "the warehouse lost it"))
    warehouse.move(first_again, "applying", "failed")
    moved_again = warehouse.run(lambda tx: operating.replay(tx, moved, "the warehouse lost it"))
    warehouse.apply(moved_again)

    assert isinstance(warehouse.start(warehouse.seal(an_order(1003, day=THIRD_DAY))), Started)


# -- a reverse on a route whose slices apply one at a time (#207 round 6) ---------------------------------


@pytest.fixture
def reversible(store: Store, tenant: Context) -> Ledger:
    """The route of a dataset by day whose destination can reverse."""
    dataset_id, routes = a_catalog(store, tenant, {"warehouse": {"destination": {"can_reverse": True}}})
    return Ledger(store, tenant, dataset_id, routes["warehouse"])


def reverse(route: Ledger, delivery_id: UUID) -> None:
    route.run(lambda tx: operating.reverse(tx, delivery_id, "sent in error"))


def test_an_older_slices_delivery_is_not_reversed_while_a_delivery_of_another_slice_is_being_sent(reversible: Ledger):
    """Its reverse would run beside the newer copy and could undo it at the destination."""
    old_slice = reversible.seal(an_order(1001))
    reversible.apply(old_slice)
    moved = reversible.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    reversible.started(moved)

    with pytest.raises(OperationRefusedError) as refused:
        reverse(reversible, old_slice)

    assert str(refused.value) == f"delivery {moved} (version 1) is being delivered"


def test_an_older_slices_delivery_is_not_reversed_once_another_slice_applied_one_after_it(reversible: Ledger):
    old_slice = reversible.seal(an_order(1001))
    reversible.apply(old_slice)
    moved = reversible.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    reversible.apply(moved)

    with pytest.raises(OperationRefusedError) as refused:
        reverse(reversible, old_slice)

    assert str(refused.value) == f"delivery {moved} (version 1) was applied after this one was applied"


def test_a_reverse_waits_for_no_retry_of_another_slice_cut_short(reversible: Ledger):
    """A reverse, a replay and a retry would wait each for the next: the reverse is refused while one is in flight."""
    reversible.apply(reversible.seal(an_order(1001)))
    second = reversible.seal(an_order(1001, amount="11.00"))
    reversible.apply(second)
    other_slice = reversible.seal(an_order(1002, day=NEXT_DAY))
    reversible.started(other_slice)  # cut short by a passing error, to be tried again

    with pytest.raises(OperationRefusedError) as refused:
        reverse(reversible, second)

    assert str(refused.value) == f"delivery {other_slice} (version 1) is being delivered"


def test_an_older_version_is_not_replayed_while_a_newer_one_of_its_slice_is_being_reversed(reversible: Ledger):
    """Else the replay would wait for a slice in flight, the reverse for the replay, and a retry for the reverse."""
    first = reversible.seal(an_order(1001))
    reversible.apply(first)
    second = reversible.seal(an_order(1001, amount="11.00"))
    reversible.apply(second)
    reverse(reversible, second)

    with pytest.raises(OperationRefusedError) as refused:
        reversible.run(lambda tx: operating.replay(tx, first, "the warehouse lost it"))

    assert str(refused.value) == "version 2 of the slice is reversing"


def test_a_reverse_waits_for_no_older_copy_sent_again_in_its_slice_behind_a_retry_of_another_slice(
    reversible: Ledger,
):
    """The retry waits for the reverse, the resend for the retry: the reverse, sending, waits only for one sending."""
    retried = reversible.seal(an_order(2002, day=NEXT_DAY))
    reversible.move(retried, "applying", "failed")
    set_aside = set_aside_by_the_destination(reversible, reversible.seal(an_order(1001)))
    last = reversible.seal(an_order(1003))
    reversible.apply(last)
    reverse(reversible, last)
    reversible.run(lambda tx: operating.retry(tx, retried))
    resent = reversible.run(lambda tx: resending.resend(tx, set_aside))

    assert (
        isinstance(reversible.start(last), Started),
        reversible.start(retried),
        reversible.start(resent),
    ) == (True, WaitingBehind(last, "reversing"), WaitingBehind(retried, "waiting"))


# -- the one rule, checked at every start (#207 round 9) -----------------------------------------------


def expire_attempts(route: Ledger, delivery_id: UUID) -> None:
    """The delivery's running attempts' leases ran out: its workers died."""
    route.run(
        lambda tx: tx.execute(
            "UPDATE fcon.delivery_attempt SET lease_ends_at = statement_timestamp() - interval '1 minute'"
            " WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s AND state = 'running'",
            {"id": delivery_id},
        )
    )


def set_tasks(route: Ledger, delivery_id: UUID, force_task: Callable[..., None], state: str) -> None:
    for task_id in tasks_of(route, delivery_id):
        force_task(route.tenant, task_id, state=state)


def test_a_replay_accepted_while_a_newer_delivery_was_applying_waits_at_its_start_once_that_one_failed_after_writing(
    warehouse: Ledger,
):
    """Its request saw nothing in the way; its start sees the failure and sends nothing (finding 1)."""
    destination: Destination = {}
    old_slice = warehouse.seal(an_order(1001))
    new_slice = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    send_if_free(warehouse, destination, old_slice)
    in_flight = warehouse.started(new_slice)
    replayed = warehouse.run(lambda tx: operating.replay(tx, old_slice, "the warehouse lost it"))
    destination["1001"] = "12.00"  # written; its answer is lost
    warehouse.run(lambda tx: recording.fail(tx, in_flight, "lasting", "the connection dropped"))

    assert warehouse.start(replayed) == WaitingBehind(new_slice, "failed")


def test_a_stranded_delivery_retried_while_another_slice_sends_waits_for_it_whatever_their_commits(
    warehouse: Ledger, force_task: Callable[..., None]
):
    """Its own lease ran out and its task failed; once retried it resumes behind the later one in flight (finding 2)."""
    stranded = warehouse.seal(an_order(1001))
    moved = warehouse.seal(an_order(1001, day=NEXT_DAY, amount="12.00"))
    warehouse.started(stranded)
    expire_attempts(warehouse, stranded)
    set_tasks(warehouse, stranded, force_task, "failed")
    warehouse.started(moved)
    set_tasks(warehouse, stranded, force_task, "queued")

    assert warehouse.start(stranded) == WaitingBehind(moved, "applying")


def test_an_earlier_waiting_delivery_whose_task_failed_holds_up_only_its_own_slice(
    warehouse: Ledger, force_task: Callable[..., None]
):
    """Its workers died before it started; nothing will start it, so another slice goes on (finding 3)."""
    unstarted = warehouse.seal(an_order(1001))
    other = warehouse.seal(an_order(1002, day=NEXT_DAY))
    set_tasks(warehouse, unstarted, force_task, "failed")

    assert isinstance(warehouse.start(other), Started)


RULE = [  # the other slice's delivery: its state, whether it has an open task, before or after; whether it holds this one up
    ("waiting", True, "earlier", True),
    ("waiting", True, "later", False),
    ("waiting", False, "earlier", False),
    ("waiting", False, "later", False),
    ("applying", True, "earlier", True),
    ("applying", True, "later", True),
    ("applying", False, "earlier", False),
    ("applying", False, "later", False),
    ("reversing", True, "earlier", True),
    ("reversing", True, "later", True),
    ("reversing", False, "earlier", False),
    ("reversing", False, "later", False),
]


@pytest.mark.parametrize(
    ("state", "has_task", "when", "holds_up"), RULE, ids=[f"{a}-{'task' if b else 'none'}-{c}" for a, b, c, _ in RULE]
)
def test_the_rule_of_another_slices_delivery_holding_up_a_delivery_not_started(
    reversible: Ledger, force_task: Callable[..., None], state: str, has_task: bool, when: str, holds_up: bool
):
    """A delivery of another slice holds this one up only while it has an open task: sending now, or the earlier one waiting."""

    def other_slice() -> UUID:
        return reversible.seal(an_order(2001))

    def this() -> UUID:
        return reversible.seal(an_order(2002, day=NEXT_DAY))

    if when == "earlier":
        other, mine = other_slice(), this()
    else:
        mine, other = this(), other_slice()
    set_tasks(reversible, mine, force_task, "cancelled")  # out of the way while the other one is set up
    if state == "reversing":
        reversible.apply(other)
        reverse(reversible, other)
    if state in {"applying", "reversing"}:
        reversible.started(other)
    if not has_task:
        set_tasks(reversible, other, force_task, "failed")
    set_tasks(reversible, mine, force_task, "queued")

    answer = reversible.start(mine)

    assert (answer == WaitingBehind(other, state)) if holds_up else isinstance(answer, Started)
