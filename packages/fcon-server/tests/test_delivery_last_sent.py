"""The record last sent to a route's destination for each change (approval-gate, decision 6).

A destination that can't be read is compared with what the ledger says it was sent last: None for
a record it lacks, and nothing at all where what it was sent is no longer known.
"""

from collections.abc import Callable
from uuid import UUID

import pytest
from server_kit import Ledger, a_catalog, an_order

from fcon_sdk.boundary.secrets import MASK
from fcon_sdk.changes import Record
from fcon_sdk.core.partitions import Values
from fcon_server.delivery import operating, recording, sending
from fcon_server.delivery.last_sent import last_sent
from fcon_server.delivery.recording import Answer, Outcome
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store, Transaction

pytestmark = pytest.mark.database

type SetSetting = Callable[[Context, UUID, str, str], None]

DAY: list[Values] = [{"day": "2026-10-18"}]  # the slice of every order whose day is not given


def send(route: Ledger, delivery_id: UUID, outcome: Outcome = "applied", payload: Record | None = None) -> None:
    """Sends every block of the delivery, each change answered `outcome` and recorded as `payload` when given one."""
    attempt = route.started(delivery_id)

    def every_block(tx: Transaction) -> None:
        for block in sending.blocks_to_send(tx, attempt):
            changes = sending.block_changes(tx, attempt, block.number).changes
            answers = [Answer.to(change, outcome, payload=payload) for change in changes]
            recording.block_done(tx, attempt, block.number, answers)
        recording.finish(tx, attempt)

    route.run(every_block)


def sent(route: Ledger, *change_ids: str) -> dict[str, Record | None]:
    return route.run(lambda tx: last_sent(tx, route.route_id, change_ids))


def amounts(route: Ledger, *change_ids: str) -> dict[str, object]:
    """The amount last sent for each change, None for a record the destination lacks."""
    return {each: record and record["amount"] for each, record in sent(route, *change_ids).items()}


def replacing_route(store: Store, tenant: Context) -> Ledger:
    """A route that replaces whole slices."""
    dataset_id, routes = a_catalog(store, tenant, {"archive": {"write_mode": "replace_slice"}})
    return Ledger(store, tenant, dataset_id, routes["archive"])


def test_a_change_never_sent_is_of_a_record_the_destination_lacks(warehouse: Ledger):
    assert sent(warehouse, "1001#0") == {"1001#0": None}


def test_no_changes_have_nothing_last_sent(warehouse: Ledger):
    assert sent(warehouse) == {}


def test_the_record_last_sent_is_given_as_it_was_recorded(warehouse: Ledger):
    warehouse.apply(warehouse.seal(an_order(1001, amount="10.00")))

    assert sent(warehouse, "1001#0") == {"1001#0": an_order(1001, amount="10.00")}


def test_the_newest_delivery_of_each_record_says_what_was_sent_last(warehouse: Ledger):
    warehouse.apply(warehouse.seal(an_order(1001), an_order(1002)))
    warehouse.apply(warehouse.seal(an_order(1001, amount="12.00")))

    assert amounts(warehouse, "1001#0", "1002#0") == {"1001#0": "12.00", "1002#0": "10.00"}


def test_records_sent_in_several_blocks_are_all_found(warehouse: Ledger, tenant: Context, set_setting: SetSetting):
    set_setting(tenant, warehouse.route_id, "batch-size", "1")
    warehouse.apply(warehouse.seal(an_order(1001), an_order(1002, amount="20.00"), an_order(1003, amount="30.00")))

    assert amounts(warehouse, "1001#0", "1003#0") == {"1001#0": "10.00", "1003#0": "30.00"}


def test_a_block_of_answers_that_is_not_needed_is_not_read(warehouse: Ledger, tenant: Context, set_setting: SetSetting):
    set_setting(tenant, warehouse.route_id, "batch-size", "1")
    warehouse.apply(warehouse.seal(an_order(1001), an_order(1002, amount="20.00")))
    unreadable = """
        UPDATE fcon.delivery_answer SET data = 'x' WHERE tenant_id = %(tenant_id)s AND block_number = 0
    """
    warehouse.run(lambda tx: tx.execute(unreadable))

    assert amounts(warehouse, "1002#0") == {"1002#0": "20.00"}


def test_a_record_already_there_when_it_was_sent_counts_as_sent(warehouse: Ledger):
    send(warehouse, warehouse.seal(an_order(1001)), "already_current")

    assert amounts(warehouse, "1001#0") == {"1001#0": "10.00"}


def test_a_change_the_destination_refused_leaves_the_value_before_it(warehouse: Ledger):
    warehouse.apply(warehouse.seal(an_order(1001)))
    send(warehouse, warehouse.seal(an_order(1001, amount="12.00")), "refused")

    assert amounts(warehouse, "1001#0") == {"1001#0": "10.00"}


def test_a_record_deleted_since_is_one_the_destination_lacks(warehouse: Ledger):
    warehouse.apply(warehouse.seal(an_order(1001), an_order(1002)))
    warehouse.apply(warehouse.seal(an_order(1002), slices=DAY))

    assert sent(warehouse, "1001#0") == {"1001#0": None}


def test_a_record_left_out_when_its_slice_was_replaced_is_one_the_destination_lacks(store: Store, tenant: Context):
    archive = replacing_route(store, tenant)
    archive.apply(archive.seal(an_order(1001), an_order(1002)))
    archive.apply(archive.seal(an_order(1002), slices=DAY))

    assert amounts(archive, "1001#0", "1002#0") == {"1001#0": None, "1002#0": "10.00"}


def test_replacing_another_slice_leaves_what_a_record_was_sent_with(store: Store, tenant: Context):
    archive = replacing_route(store, tenant)
    archive.apply(archive.seal(an_order(1001)))
    archive.apply(archive.seal(an_order(1002, day="2026-10-19")))

    assert amounts(archive, "1001#0") == {"1001#0": "10.00"}


def expire_answers(route: Ledger, delivery_id: UUID) -> None:
    """Removes the delivery's answers, as retention does with a day's."""
    route.run(
        lambda tx: tx.execute(
            "DELETE FROM fcon.delivery_answer WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s",
            {"id": delivery_id},
        )
    )


def test_a_change_whose_answers_expired_is_left_out(warehouse: Ledger):
    first = warehouse.seal(an_order(1001), an_order(1002))
    warehouse.apply(first)
    warehouse.apply(warehouse.seal(an_order(1002, amount="12.00")))
    expire_answers(warehouse, first)

    assert amounts(warehouse, "1001#0", "1002#0") == {"1002#0": "12.00"}


def reversible_route(store: Store, tenant: Context) -> Ledger:
    """A route whose destination can reverse."""
    dataset_id, routes = a_catalog(store, tenant, {"warehouse": {"destination": {"can_reverse": True}}})
    return Ledger(store, tenant, dataset_id, routes["warehouse"])


def test_a_reversed_delivery_is_not_the_last_one_sent(store: Store, tenant: Context):
    route = reversible_route(store, tenant)
    route.apply(route.seal(an_order(1001)))
    later = route.seal(an_order(1001, amount="12.00"), an_order(1002))
    route.apply(later)
    route.run(lambda tx: operating.reverse(tx, later, "posted twice"))
    attempt = route.started(later)
    route.run(lambda tx: operating.end_reverse(tx, attempt))

    assert amounts(route, "1001#0", "1002#0") == {"1001#0": "10.00", "1002#0": None}


def test_a_change_of_a_delivery_being_reversed_is_left_out(store: Store, tenant: Context):
    route = reversible_route(store, tenant)
    delivery_id = route.seal(an_order(1001))
    route.apply(delivery_id)
    route.run(lambda tx: operating.reverse(tx, delivery_id, "posted twice"))

    assert sent(route, "1001#0") == {}


def test_a_delete_being_reversed_is_left_out(store: Store, tenant: Context):
    route = reversible_route(store, tenant)
    route.apply(route.seal(an_order(1001), an_order(1002)))
    later = route.seal(an_order(1002), slices=DAY)
    route.apply(later)
    route.run(lambda tx: operating.reverse(tx, later, "deleted by mistake"))

    assert sent(route, "1001#0") == {}


def test_a_change_of_a_superseded_delivery_is_left_out(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    attempt = warehouse.started(delivery_id)

    def first_block_only(tx: Transaction) -> None:
        changes = sending.block_changes(tx, attempt, 0).changes
        recording.block_done(tx, attempt, 0, [Answer.to(change, "applied") for change in changes])
        recording.fail(tx, attempt, "lasting", "down")

    warehouse.run(first_block_only)
    warehouse.move(delivery_id, "superseded")

    assert sent(warehouse, "1001#0") == {}


@pytest.mark.parametrize(
    "masked",
    [MASK, f"Bearer {MASK}", {"note": [MASK]}, {MASK: 1}],
    ids=["the-whole-value", "part-of-a-text", "inside-a-list", "a-name-inside"],
)
def test_a_field_recorded_masked_is_left_out_of_its_record(warehouse: Ledger, masked: object):
    send(warehouse, warehouse.seal(an_order(1001)), payload={"amount": "10.00", "code": masked})

    assert sent(warehouse, "1001#0") == {"1001#0": {"amount": "10.00"}}


def test_a_field_whose_name_was_masked_is_left_out_of_its_record(warehouse: Ledger):
    send(warehouse, warehouse.seal(an_order(1001)), payload={"amount": "10.00", f"x-{MASK}": 1})

    assert sent(warehouse, "1001#0") == {"1001#0": {"amount": "10.00"}}


def test_another_routes_deliveries_say_nothing_of_this_one(store: Store, tenant: Context):
    dataset_id, routes = a_catalog(store, tenant, {"warehouse": {}, "ledger": {}})
    warehouse, books = (Ledger(store, tenant, dataset_id, routes[name]) for name in ("warehouse", "ledger"))
    warehouse.apply(warehouse.seal(an_order(1001)))

    assert sent(books, "1001#0") == {"1001#0": None}
