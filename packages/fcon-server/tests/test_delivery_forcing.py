"""A forced delivery: records a force push found unchanged, sent again to a route (sync-by-id, design decision 4; ADR 0060).

It lists keys, not records: each key's copy is read when it is sent, from the version that last
changed the record, carrying the delivery's commit, or that version's when newer, so the guard
leaves out what a route holds newer. A record gone meanwhile is left out. It goes after the deliveries already made in its slice,
waits on a paused route, goes through the route's approval rules, and runs as manual work.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

import psycopg
import pytest
from gate_kit import Shop, new_route, send, waiting
from server_kit import Ledger, an_order

from fcon_server.delivery import forcing, recording, sending, starting
from fcon_server.delivery.order import Paused, WaitingBehind
from fcon_server.delivery.routes import route
from fcon_server.delivery.sending import RecordsGoneError
from fcon_server.store.context import Context
from fcon_server.store.tables import SYNC_REQUEST
from fcon_server.store.transaction import Store, Transaction

pytestmark = pytest.mark.database

type SetSetting = Callable[[Context, UUID, str, str], None]

DAY = [{"day": "2026-10-18"}]


@dataclass(frozen=True)
class Slice:
    partition_id: UUID


def slice_of(tx: Transaction, warehouse: Ledger, key: str) -> UUID:
    found = tx.fetch_one(
        Slice,
        "SELECT partition_id FROM fcon.record_state"
        " WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s AND key = %(key)s",
        {"dataset_id": warehouse.dataset_id, "key": key},
    )
    assert found is not None
    return found.partition_id


def forced(warehouse: Ledger, *keys: str) -> UUID:
    """Makes the route's forced delivery of these keys, of the first key's slice; gives it."""

    def make(tx: Transaction) -> UUID:
        partition_id = slice_of(tx, warehouse, keys[0])
        values = {"dataset_id": warehouse.dataset_id, "keys": list(keys), "is_force": True, "reason": "lost"}
        request_id = UUID(str(tx.insert(SYNC_REQUEST, values)["id"]))
        to = [route(tx, warehouse.route_id)]
        [made] = forcing.add_forced(tx, request_id, warehouse.dataset_id, to, partition_id, keys)
        return made

    return warehouse.run(make)


def sent(warehouse: Ledger, delivery_id: UUID) -> list[tuple[str, object, int]]:
    """Sends the delivery whole, every change applied; gives each change sent: its key, amount and commit."""
    attempt = warehouse.started(delivery_id)
    changes: list[sending.Change] = []

    def send_all(tx: Transaction) -> None:
        for block in sending.blocks_to_send(tx, attempt):
            found = sending.block_changes(tx, attempt, block.number).changes
            changes.extend(found)
            answers = [recording.Answer.to(each, "applied", dest_id=f"W-{each.key}") for each in found]
            recording.block_done(tx, attempt, block.number, answers)
        recording.finish(tx, attempt)

    warehouse.run(send_all)
    return [(each.key, each.fields.get("amount"), each.commit_number) for each in changes]


@dataclass(frozen=True)
class Commit:
    commit_number: int


def last_commit(warehouse: Ledger) -> int:
    found = warehouse.run(
        lambda tx: tx.fetch_one(
            Commit,
            "SELECT last_commit_number AS commit_number FROM fcon.dataset_progress"
            " WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s",
            {"dataset_id": warehouse.dataset_id},
        )
    )
    assert found is not None
    return found.commit_number


def test_a_forced_delivery_sends_each_records_current_copy_with_the_deliverys_commit(warehouse: Ledger):
    """Read as current when sent, it is as new as every commit sealed before the force push."""
    warehouse.apply(warehouse.seal(an_order(1001, amount="10.50")))
    warehouse.apply(warehouse.seal(an_order(1002)))

    assert sent(warehouse, forced(warehouse, "1001")) == [("1001", "10.50", 2)]


def test_keys_of_one_version_are_each_found_in_their_own_block(warehouse: Ledger):
    warehouse.apply(
        warehouse.seal(an_order(1001, amount="1.00"), an_order(1002, amount="2.00"), an_order(1003), block_size=1)
    )

    assert sorted(sent(warehouse, forced(warehouse, "1003", "1001"))) == [("1001", "1.00", 1), ("1003", "10.00", 1)]


def test_a_forced_delivery_goes_after_the_deliveries_already_made_in_its_slice(warehouse: Ledger):
    live = warehouse.seal(an_order(1001))

    made = forced(warehouse, "1001")

    assert (warehouse.read(made).commit_number, warehouse.start(made)) == (
        last_commit(warehouse),
        WaitingBehind(live, "waiting"),
    )


def test_a_record_changed_after_the_force_push_is_sent_as_its_newest_copy(warehouse: Ledger):
    warehouse.apply(warehouse.seal(an_order(1001, amount="10.00")))
    made = forced(warehouse, "1001")

    warehouse.read_in(an_order(1001, amount="12.00"))

    assert sent(warehouse, made) == [("1001", "12.00", 2)]


def test_a_force_push_sends_the_current_copy_past_a_later_state_delivery_that_sent_nothing_of_it(warehouse: Ledger):
    """The route's old transform deleted it in the route's restart, with nothing at the destination (#207 replay check).

    The forced copy is read as current when sent, so it is as new as the slice's last commit then.
    """
    warehouse.seal(an_order(1001, amount="10.50"))
    warehouse.seal(an_order(1002))
    warehouse.run(lambda tx: starting.start_route(tx, warehouse.route_id, "restarted"))
    restart = warehouse.deliveries()[-1]
    attempt = warehouse.started(restart)

    def old_transform_deletes_1001(tx: Transaction) -> None:
        for block in sending.blocks_to_send(tx, attempt):
            changes = sending.block_changes(tx, attempt, block.number).changes
            answers = [recording.Answer.to(each, "applied", dest_id="W-1002") for each in changes if each.key == "1002"]
            recording.block_done(tx, attempt, block.number, answers, sent=changes)
        recording.finish(tx, attempt)

    warehouse.run(old_transform_deletes_1001)

    assert [(key, amount) for key, amount, _ in sent(warehouse, forced(warehouse, "1001"))] == [("1001", "10.50")]


def test_a_record_moved_to_another_slice_after_the_force_push_is_left_out_for_the_moves_own_delivery(
    warehouse: Ledger,
):
    """Its block is labelled with the forced delivery's slice, so the copy now of another goes in the move's (#207 round 7)."""
    warehouse.apply(warehouse.seal(an_order(1001, amount="10.00")))
    made = forced(warehouse, "1001")

    warehouse.read_in(an_order(1001, amount="12.00", day="2026-10-19"))

    assert sent(warehouse, made) == []


def test_a_record_deleted_after_the_force_push_is_left_out(warehouse: Ledger):
    warehouse.apply(warehouse.seal(an_order(1001), an_order(1002)))
    made = forced(warehouse, "1001", "1002")

    warehouse.read_in(an_order(1002), slices=DAY)  # a complete read of the day without 1001: it is deleted

    assert [key for key, _, _ in sent(warehouse, made)] == ["1002"]


def test_a_record_the_route_holds_newer_is_left_out(warehouse: Ledger, database_url: str):
    warehouse.apply(warehouse.seal(an_order(1001)))
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "UPDATE fcon.cross_reference SET applied_commit = 6 WHERE route_id = %s", (warehouse.route_id,)
        )
    attempt = warehouse.started(forced(warehouse, "1001"))

    block = warehouse.run(lambda tx: sending.block_changes(tx, attempt, 0))

    assert (block.changes, block.replaced) == ([], 1)


def test_a_record_whose_version_is_no_longer_kept_fails_the_delivery_saying_so(warehouse: Ledger, database_url: str):
    warehouse.apply(warehouse.seal(an_order(1001)))
    attempt = warehouse.started(forced(warehouse, "1001"))
    with psycopg.connect(database_url) as connection:
        connection.execute("UPDATE fcon.version SET state = 'expired' WHERE dataset_id = %s", (warehouse.dataset_id,))

    with pytest.raises(RecordsGoneError, match="1001"):
        warehouse.run(lambda tx: sending.block_changes(tx, attempt, 0))


def test_a_forced_delivery_counts_one_block_per_batch_of_keys(warehouse: Ledger):
    warehouse.apply(warehouse.seal(an_order(1001), an_order(1002)))
    attempt = warehouse.started(forced(warehouse, "1001", "1002"))

    assert warehouse.run(lambda tx: sending.count_changes(tx, attempt, deletes_only=False)) == 2


def test_a_forced_delivery_waits_on_a_paused_route(warehouse: Ledger, set_setting: SetSetting):
    warehouse.apply(warehouse.seal(an_order(1001)))
    until = datetime.now(UTC) + timedelta(hours=1)
    set_setting(warehouse.tenant, warehouse.route_id, "paused-until", until.isoformat())

    assert isinstance(warehouse.start(forced(warehouse, "1001")), Paused)


def test_a_forced_delivery_is_held_by_the_routes_approval_rules(store: Store, tenant: Context, set_setting: SetSetting):
    shop, prices_out = Shop(), new_route(store, tenant)({})
    prices_out.apply(prices_out.seal(an_order(1001)))
    set_setting(tenant, prices_out.route_id, "approval", "every-record")

    send(prices_out, shop, prices_out.started(forced(prices_out, "1001")))

    assert (shop.got, waiting(prices_out)) == ([], [("1001", None)])


@dataclass(frozen=True)
class Trigger:
    trigger: str


def test_a_forced_delivery_runs_as_manual_work(warehouse: Ledger):
    warehouse.apply(warehouse.seal(an_order(1001)))

    made = forced(warehouse, "1001")

    found = warehouse.run(
        lambda tx: tx.fetch_one(
            Trigger,
            "SELECT trigger FROM fcon.task WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s",
            {"id": made},
        )
    )
    assert found == Trigger("manual")


def test_a_forced_delivery_lists_its_keys_audited(warehouse: Ledger, database_url: str):
    warehouse.apply(warehouse.seal(an_order(1001), an_order(1002)))

    made = forced(warehouse, "1002", "1001")

    with psycopg.connect(database_url) as connection:
        audited = connection.execute(
            "SELECT count(*) FROM fcon.audit WHERE table_name = 'fcon.forced_record' AND after ->> 'delivery_id' = %s",
            (str(made),),
        ).fetchone()
    assert (warehouse.run(lambda tx: forcing.forced_keys(tx, made)), audited) == (["1001", "1002"], (2,))
