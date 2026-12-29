"""What a sender asks the ledger while it sends (delivery-ledger, design decisions 1 and 4, adversarial review 1 to 3).

The blocks still to send, each maybe sent when an earlier attempt started it and none recorded
it; each block's changes, from the version, the slice's state as of the delivery's commit, or the
records released into it; never a key the route already holds newer; and the attempt's lease,
which every service checks.
"""

import logging
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, replace
from datetime import timedelta
from uuid import UUID

import psycopg
import pytest
from server_kit import Ledger, a_catalog, an_order

from fcon_server.data import snapshot
from fcon_server.data.reading import start_read
from fcon_server.data.versions import Dataset
from fcon_server.delivery import operating, order, recording, routes, sending
from fcon_server.delivery.order import Started
from fcon_server.delivery.sending import BlockToSend, Change, LeaseLostError, RecordsGoneError
from fcon_server.store.context import Context
from fcon_server.store.errors import StoreError
from fcon_server.store.ids import new_id
from fcon_server.store.tables import CROSS_REFERENCE, DELIVERY_BLOCK, HOLD, WAITING_RECORD
from fcon_server.store.transaction import Store, Transaction

pytestmark = pytest.mark.database

type SetSetting = Callable[[Context, UUID, str, str], None]


def end_lease(database_url: str, delivery_id: UUID) -> None:
    with psycopg.connect(database_url) as connection:
        connection.execute(
            b"UPDATE fcon.delivery_attempt SET lease_ends_at = statement_timestamp() - interval '1 second'"
            b" WHERE delivery_id = %s",
            [delivery_id],
        )


@dataclass(frozen=True)
class Lease:
    block_started: int | None
    seconds_left: float


def lease_of(warehouse: Ledger, attempt: Started) -> Lease:
    with warehouse.store.transaction(warehouse.tenant) as tx:
        found = tx.fetch_one(
            Lease,
            "SELECT block_started, extract(epoch FROM lease_ends_at - statement_timestamp())::float AS seconds_left"
            " FROM fcon.delivery_attempt WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s"
            " AND number = %(number)s",
            {"id": attempt.delivery_id, "number": attempt.attempt},
        )
    assert found is not None
    return found


def test_renewing_moves_the_lease_on(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    attempt = warehouse.run(lambda tx: order.start(tx, delivery_id, lease=timedelta(seconds=5)))
    assert isinstance(attempt, Started)

    warehouse.run(lambda tx: sending.renew(tx, attempt))

    assert lease_of(warehouse, attempt).seconds_left > 20


def test_an_attempt_whose_lease_passed_is_lost(warehouse: Ledger, database_url: str):
    delivery_id = warehouse.seal(an_order(1001))
    attempt = warehouse.started(delivery_id)
    end_lease(database_url, delivery_id)

    with pytest.raises(LeaseLostError):
        warehouse.run(lambda tx: sending.renew(tx, attempt))


def test_an_attempt_that_another_ended_is_lost(warehouse: Ledger, database_url: str):
    delivery_id = warehouse.seal(an_order(1001))
    first = warehouse.started(delivery_id)
    end_lease(database_url, delivery_id)
    warehouse.started(delivery_id)

    with pytest.raises(LeaseLostError):
        warehouse.run(lambda tx: sending.blocks_to_send(tx, first))


def test_a_block_started_is_recorded_on_the_attempt(warehouse: Ledger):
    attempt = warehouse.started(warehouse.seal(an_order(1001)))

    warehouse.run(lambda tx: sending.mark_block_started(tx, attempt, 0))

    assert lease_of(warehouse, attempt).block_started == 0


def test_a_version_of_changes_is_sent_in_blocks_of_the_routes_batch_size(
    warehouse: Ledger, set_setting: Callable[[Context, UUID, str, str], None]
):
    set_setting(warehouse.tenant, warehouse.route_id, "batch-size", "2")
    attempt = warehouse.started(warehouse.seal(an_order(1001), an_order(1002), an_order(1003), block_size=2))

    assert warehouse.run(lambda tx: sending.blocks_to_send(tx, attempt)) == [
        BlockToSend(0, maybe_sent=False),
        BlockToSend(1, maybe_sent=False),
    ]


def test_a_blocks_changes_are_its_records_in_order(
    warehouse: Ledger, set_setting: Callable[[Context, UUID, str, str], None]
):
    set_setting(warehouse.tenant, warehouse.route_id, "batch-size", "2")
    attempt = warehouse.started(warehouse.seal(an_order(1001), an_order(1002), an_order(1003), block_size=2))

    block = warehouse.run(lambda tx: sending.block_changes(tx, attempt, 1))

    assert block.changes == [Change("1003#0", "1003", "upsert", {**an_order(1003)}, 2, 0, 1)]


def test_a_record_left_unchanged_is_not_sent(warehouse: Ledger):
    warehouse.seal(an_order(1001), an_order(1002))
    warehouse.move(warehouse.deliveries()[0], "skipped")
    attempt = warehouse.started(warehouse.seal(an_order(1001), an_order(1002, amount="12.00")))

    block = warehouse.run(lambda tx: sending.block_changes(tx, attempt, 0))

    assert [change.key for change in block.changes] == ["1002"]


def test_a_deleted_record_is_sent_as_a_delete_with_its_last_stored_content(warehouse: Ledger):
    warehouse.seal(an_order(1001), an_order(1002, amount="12.00"))
    warehouse.move(warehouse.deliveries()[0], "skipped")
    attempt = warehouse.started(warehouse.seal(an_order(1001), slices=[{"day": "2026-10-18"}]))

    block = warehouse.run(lambda tx: sending.block_changes(tx, attempt, 0))

    assert [(change.key, change.op, change.fields["amount"]) for change in block.changes] == [
        ("1002", "delete", "12.00")
    ]


def test_a_delete_moved_to_the_whole_slice_is_sent_with_its_last_content_in_the_slice_it_moved_from(
    warehouse: Ledger,
):
    """A poll added order 1001 to its day while a fetch, unsealed, found it gone and noted it in the whole slice (#207)."""
    dataset = replace(warehouse.dataset, is_pushed=True)
    poll = start_read(warehouse.store, warehouse.tenant, dataset)
    poll.add_block([an_order(1001, amount="12.00")])
    gone = start_read(warehouse.store, warehouse.tenant, dataset, way="fetch")
    gone.add_deletes(["1001"])
    poll.seal()
    gone.seal()
    added, deleted = warehouse.deliveries()
    warehouse.apply(added)

    block = warehouse.run(lambda tx: sending.block_changes(tx, warehouse.started(deleted), 0))

    assert [(change.key, change.op, change.fields.get("amount")) for change in block.changes] == [
        ("1001", "delete", "12.00")
    ]


def test_an_older_copy_retried_is_left_out_where_the_route_holds_any_piece_of_its_record_newer(warehouse: Ledger):
    """A transform split the newer copy in two and only its second piece was taken: the older copy would overwrite it."""
    older = warehouse.seal(an_order(1001))
    warehouse.move(older, "applying", "failed")
    newer = warehouse.started(warehouse.seal(an_order(1001, day="2026-10-19", amount="12.00")))

    def split_answers(tx: Transaction) -> None:
        change = sending.block_changes(tx, newer, 0).changes[0]
        refused = replace(recording.Answer.to(change, "refused", reason="no room"), change_id="1001#0")
        applied = replace(recording.Answer.to(change, "applied", dest_id="W-1001-1"), change_id="1001#1")
        recording.block_done(tx, newer, 0, [refused, applied])
        recording.finish(tx, newer)

    warehouse.run(split_answers)
    warehouse.run(lambda tx: operating.retry(tx, older))
    retried = warehouse.started(older)

    block = warehouse.run(lambda tx: sending.block_changes(tx, retried, 0))

    assert ([change.key for change in block.changes], block.replaced) == ([], 1)


def test_recording_a_block_notes_the_commit_of_a_key_no_answer_came_for_and_the_route_holds_nothing_of(
    warehouse: Ledger,
):
    """Whatever sent the block (the worker, an approval, the command line), an older copy retried later is left out."""
    older = warehouse.seal(an_order(1001))
    warehouse.move(older, "applying", "failed")
    moved = warehouse.seal(an_order(1001, day="2026-10-19"))
    warehouse.run(lambda tx: operating.skip(tx, moved, "not wanted"))
    deleted = warehouse.started(warehouse.seal(an_order(1003, day="2026-10-19"), slices=[{"day": "2026-10-19"}]))

    def nothing_sent_for_the_delete(tx: Transaction) -> None:
        changes = sending.block_changes(tx, deleted, 0).changes
        answers = [recording.Answer.to(each, "applied", dest_id="W-1003") for each in changes if each.key == "1003"]
        recording.block_done(tx, deleted, 0, answers, sent=changes)
        recording.finish(tx, deleted)

    warehouse.run(nothing_sent_for_the_delete)
    warehouse.run(lambda tx: operating.retry(tx, older))
    retried = warehouse.started(older)

    assert [change.key for change in warehouse.run(lambda tx: sending.block_changes(tx, retried, 0)).changes] == []


def test_a_blocks_deletes_of_one_commit_read_only_their_keys_last_content_once(
    warehouse: Ledger, monkeypatch: pytest.MonkeyPatch
):
    warehouse.seal(an_order(1001), an_order(1002), an_order(1003))
    warehouse.move(warehouse.deliveries()[0], "skipped")
    attempt = warehouse.started(warehouse.seal(an_order(1001), slices=[{"day": "2026-10-18"}]))
    reads: list[tuple[int, list[str]]] = []

    def counted(
        tx: Transaction, dataset: Dataset, partition_id: UUID, keys: Collection[str], commit_number: int
    ) -> snapshot.Content:
        reads.append((commit_number, sorted(keys)))
        return snapshot.slice_records_as_of(tx, dataset, partition_id, keys, commit_number)

    monkeypatch.setattr(sending, "slice_records_as_of", counted)

    block = warehouse.run(lambda tx: sending.block_changes(tx, attempt, 0))

    assert ([change.key for change in block.changes], reads) == (["1002", "1003"], [(1, ["1002", "1003"])])


def test_a_crash_after_a_block_resumes_at_the_next_maybe_sent(
    warehouse: Ledger, database_url: str, set_setting: Callable[[Context, UUID, str, str], None]
):
    set_setting(warehouse.tenant, warehouse.route_id, "batch-size", "1")
    delivery_id = warehouse.seal(an_order(1001), an_order(1002), block_size=1)
    first = warehouse.started(delivery_id)

    def send_block_0_then_start_block_1(tx: Transaction) -> None:
        sending.mark_block_started(tx, first, 0)
        tx.insert(DELIVERY_BLOCK, {"delivery_id": delivery_id, "number": 0, "idempotency_key": "k0"})
        sending.mark_block_started(tx, first, 1)

    warehouse.run(send_block_0_then_start_block_1)
    end_lease(database_url, delivery_id)
    second = warehouse.started(delivery_id)

    assert warehouse.run(lambda tx: sending.blocks_to_send(tx, second)) == [BlockToSend(1, maybe_sent=True)]


@pytest.fixture
def whole_slices(store: Store, tenant: Context, set_setting: SetSetting) -> Ledger:
    dataset_id, routes = a_catalog(store, tenant, {"archive": {"write_mode": "replace_slice"}})
    set_setting(tenant, routes["archive"], "batch-size", "2")
    return Ledger(store, tenant, dataset_id, routes["archive"])


def test_a_slices_state_is_sent_in_blocks_of_the_routes_batch_size(whole_slices: Ledger):
    attempt = whole_slices.started(whole_slices.seal(an_order(1003), an_order(1001), an_order(1002)))

    assert whole_slices.run(lambda tx: sending.blocks_to_send(tx, attempt)) == [
        BlockToSend(0, maybe_sent=False),
        BlockToSend(1, maybe_sent=False),
    ]


def test_a_slices_state_is_sent_in_key_order(whole_slices: Ledger):
    attempt = whole_slices.started(whole_slices.seal(an_order(1003), an_order(1001), an_order(1002)))

    blocks = whole_slices.run(lambda tx: [sending.block_changes(tx, attempt, number) for number in (0, 1)])

    assert [[change.key for change in block.changes] for block in blocks] == [["1001", "1002"], ["1003"]]


def test_a_slices_state_is_read_as_of_the_deliverys_commit(whole_slices: Ledger):
    first = whole_slices.seal(an_order(1001))
    whole_slices.seal(an_order(1002))
    attempt = whole_slices.started(first)

    block = whole_slices.run(lambda tx: sending.block_changes(tx, attempt, 0))

    assert [change.key for change in block.changes] == ["1001"]


def test_a_key_the_route_holds_newer_is_left_out_and_counted_replaced(warehouse: Ledger):
    older = warehouse.seal(an_order(1001), an_order(1002))
    attempt = warehouse.started(older)

    def newer_on_the_route(tx: Transaction) -> None:
        cross_reference = {"route_id": warehouse.route_id, "dataset_id": warehouse.dataset_id, "delivery_id": older}
        tx.insert(CROSS_REFERENCE, {**cross_reference, "key": "1001", "change_id": "1001#0", "applied_commit": 9})

    warehouse.run(newer_on_the_route)

    block = warehouse.run(lambda tx: sending.block_changes(tx, attempt, 0))

    assert ([change.key for change in block.changes], block.replaced) == (["1002"], 1)


def test_the_pieces_sent_of_a_key_are_its_cross_references(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))

    def two_pieces(tx: Transaction) -> None:
        values = {"route_id": warehouse.route_id, "dataset_id": warehouse.dataset_id, "delivery_id": delivery_id}
        tx.insert(CROSS_REFERENCE, {**values, "key": "1001", "change_id": "1001#0", "applied_commit": 1})
        tx.insert(
            CROSS_REFERENCE,
            {**values, "key": "1001", "change_id": "1001#1", "destination_id": "W-7", "applied_commit": 1},
        )

    warehouse.run(two_pieces)

    assert warehouse.run(lambda tx: sending.stored_pieces(tx, warehouse.route_id, "1001")) == {
        "1001#0": None,
        "1001#1": "W-7",
    }


def test_a_piece_deleted_is_no_longer_a_stored_piece(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))

    def a_piece_deleted(tx: Transaction) -> None:
        values = {"route_id": warehouse.route_id, "dataset_id": warehouse.dataset_id, "delivery_id": delivery_id}
        tx.insert(CROSS_REFERENCE, {**values, "key": "1001", "change_id": "1001#0", "applied_commit": 1})
        tx.insert(
            CROSS_REFERENCE,
            {**values, "key": "1001", "change_id": "1001#1", "applied_commit": 1, "is_deleted": True},
        )

    warehouse.run(a_piece_deleted)

    assert warehouse.run(lambda tx: sending.stored_pieces(tx, warehouse.route_id, "1001")) == {"1001#0": None}


def released_1002(warehouse: Ledger) -> tuple[UUID, UUID]:
    """A delivery of records released into it: 1002 of the first version, taken out for approval."""
    held = warehouse.seal(an_order(1001), an_order(1002))
    released = warehouse.seal(an_order(1003))

    def release_1002_into(tx: Transaction) -> None:
        version = warehouse.read(held).version_id
        hold = tx.insert(
            HOLD,
            {
                "kind": "records",
                "route_id": warehouse.route_id,
                "dataset_id": warehouse.dataset_id,
                "delivery_id": held,
                "state": "waiting",
            },
        )
        tx.insert(
            WAITING_RECORD,
            {
                "route_id": warehouse.route_id,
                "delivery_id": held,
                "version_id": version,
                "block_number": 1,
                "row_index": 1,
                "key": "1002",
                "waits_for": "approval",
                "hold_id": hold["id"],
                "state": "released",
                "released_delivery_id": released,
            },
        )
        tx.execute(
            "UPDATE fcon.delivery SET content = 'records', kind = 'released', version_id = NULL"
            " WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": released},
        )

    warehouse.run(release_1002_into)
    warehouse.move(held, "skipped")
    return held, released


def test_a_delivery_of_released_records_sends_those_records(warehouse: Ledger):
    _, released = released_1002(warehouse)
    attempt = warehouse.started(released)

    blocks = warehouse.run(lambda tx: (sending.blocks_to_send(tx, attempt), sending.block_changes(tx, attempt, 0)))

    assert [(change.key, change.fields["amount"], change.commit_number) for change in blocks[1].changes] == [
        ("1002", "10.00", 1)
    ]
    assert blocks[0] == [BlockToSend(0, maybe_sent=False)]


def test_a_released_record_whose_version_is_lost_fails_naming_it(warehouse: Ledger, database_url: str):
    held, released = released_1002(warehouse)
    attempt = warehouse.started(released)
    with psycopg.connect(database_url) as connection:
        connection.execute(b"UPDATE fcon.version SET state = 'lost' WHERE id = %s", [warehouse.read(held).version_id])

    with pytest.raises(RecordsGoneError, match="in version 1, which is lost"):
        warehouse.run(lambda tx: sending.block_changes(tx, attempt, 0))


def test_another_tenants_delivery_is_not_found(warehouse: Ledger, new_tenant: Callable[[], Context]):
    attempt = warehouse.started(warehouse.seal(an_order(1001)))

    with pytest.raises(LookupError), warehouse.store.transaction(new_tenant()) as tx:
        sending.blocks_to_send(tx, attempt)


def test_a_dataset_not_in_the_catalog_is_not_found(warehouse: Ledger):
    with pytest.raises(LookupError):
        warehouse.run(lambda tx: routes.dataset_of(tx, new_id()))


def test_a_whole_slice_is_sent_whole_whatever_the_route_holds_newer(whole_slices: Ledger):
    delivery_id = whole_slices.seal(an_order(1001))
    attempt = whole_slices.started(delivery_id)

    def newer_on_the_route(tx: Transaction) -> None:
        values = {"route_id": whole_slices.route_id, "dataset_id": whole_slices.dataset_id, "delivery_id": delivery_id}
        tx.insert(CROSS_REFERENCE, {**values, "key": "1001", "change_id": "1001#0", "applied_commit": 9})

    whole_slices.run(newer_on_the_route)

    block = whole_slices.run(lambda tx: sending.block_changes(tx, attempt, 0))

    assert ([change.key for change in block.changes], block.replaced) == (["1001"], 0)


@dataclass(frozen=True)
class BlockCount:
    block_count: int | None


def test_a_state_delivery_keeps_its_block_count_from_its_first_attempt(whole_slices: Ledger):
    delivery_id = whole_slices.seal(an_order(1001), an_order(1002), an_order(1003))

    whole_slices.started(delivery_id)

    found = whole_slices.run(
        lambda tx: tx.fetch_one(
            BlockCount,
            "SELECT block_count FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": delivery_id},
        )
    )
    assert found == BlockCount(2)


def test_a_slice_left_with_no_records_is_replaced_by_one_empty_block(whole_slices: Ledger):
    emptied = replace(whole_slices, allows_empty=True)
    emptied.apply(emptied.seal(an_order(1001)))

    attempt = emptied.started(emptied.seal(slices=[{"day": "2026-10-18"}]))

    assert emptied.run(lambda tx: sending.blocks_to_send(tx, attempt)) == [BlockToSend(0, maybe_sent=False)]
    assert emptied.run(lambda tx: sending.block_changes(tx, attempt, 0)).changes == []


def test_a_state_deliverys_slice_is_read_once_per_attempt(whole_slices: Ledger, monkeypatch: pytest.MonkeyPatch):
    attempt = whole_slices.started(whole_slices.seal(an_order(1001), an_order(1002), an_order(1003)))
    reads: list[int] = []
    real = snapshot.content_as_of

    def counted(tx: Transaction, dataset: Dataset, partition_id: UUID, commit_number: int) -> snapshot.Content:
        reads.append(1)
        return real(tx, dataset, partition_id, commit_number)

    monkeypatch.setattr("fcon_server.delivery.slices.content_as_of", counted)

    whole_slices.run(lambda tx: [sending.block_changes(tx, attempt, number) for number in (0, 1)])

    assert len(reads) <= 1


def test_renewing_on_a_timer_keeps_the_lease_while_the_block_runs(warehouse: Ledger):
    attempt = warehouse.started(warehouse.seal(an_order(1001)))
    since = warehouse.run(lambda tx: tx.now())

    assert sending.keep_alive(warehouse.store, warehouse.tenant, attempt, since) is True


def test_renewing_stops_once_the_block_ran_longer_than_the_routes_time_limit(
    warehouse: Ledger, set_setting: SetSetting
):
    set_setting(warehouse.tenant, warehouse.route_id, "time-limit", "1s")
    attempt = warehouse.started(warehouse.seal(an_order(1001)))
    since = warehouse.run(lambda tx: tx.now()) - timedelta(seconds=5)

    assert sending.keep_alive(warehouse.store, warehouse.tenant, attempt, since) is False


def test_a_delivery_moved_under_its_sender_loses_the_lease(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    attempt = warehouse.started(delivery_id)
    warehouse.move(delivery_id, "lost")

    with pytest.raises(LeaseLostError):
        warehouse.run(lambda tx: sending.blocks_to_send(tx, attempt))


def test_renewing_stops_once_the_lease_is_lost(warehouse: Ledger, database_url: str):
    delivery_id = warehouse.seal(an_order(1001))
    attempt = warehouse.started(delivery_id)
    end_lease(database_url, delivery_id)
    since = warehouse.run(lambda tx: tx.now())

    assert sending.keep_alive(warehouse.store, warehouse.tenant, attempt, since) is False


class TestKeptAlive:
    """The timer that renews an attempt's lease while its block is in flight."""

    def test_a_renewal_the_store_refuses_is_tried_again_on_the_next_tick(
        self, store: Store, tenant: Context, monkeypatch: pytest.MonkeyPatch
    ):
        answers: list[str] = []

        def refused_then_stopped(*_: object) -> bool:
            answers.append("asked")
            if len(answers) == 1:
                raise StoreError("the database could not do this")
            return False

        monkeypatch.setattr(sending, "keep_alive", refused_then_stopped)

        with sending.KeptAlive(store, tenant, Started(new_id(), 1, 1), every=timedelta(milliseconds=20)):
            deadline = time.monotonic() + 5
            while len(answers) < 2 and time.monotonic() < deadline:
                time.sleep(0.01)

        assert answers == ["asked", "asked"]

    def test_an_unexpected_error_stops_the_timer_saying_so(
        self, store: Store, tenant: Context, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ):
        answers: list[str] = []

        def broken(*_: object) -> bool:
            answers.append("asked")
            raise RuntimeError("a bug")

        monkeypatch.setattr(sending, "keep_alive", broken)

        alive = sending.KeptAlive(store, tenant, Started(new_id(), 1, 1), every=timedelta(milliseconds=20))
        with caplog.at_level(logging.WARNING, logger="fcon.delivery"), alive:
            time.sleep(0.2)

        assert answers == ["asked"]
        assert "stopped renewing the lease of attempt 1" in caplog.text
