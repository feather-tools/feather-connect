"""What a destination has of a delivery's slice, as the approval gate counts it for a mass delete (approval-gate, decision 2)."""

from dataclasses import replace
from uuid import UUID

import psycopg
import pytest
from server_kit import Ledger, a_catalog, an_order, kept_of

from fcon_sdk.core.gate_judging import Holdings
from fcon_server.delivery import deciding, holdings, holds, operating, recording, sending
from fcon_server.delivery.holding import ToHold
from fcon_server.delivery.holdings import SliceHoldings
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role

pytestmark = pytest.mark.database


@pytest.fixture
def archive(store: Store, tenant: Context) -> Ledger:
    """A route that replaces whole slices."""
    dataset_id, routes = a_catalog(store, tenant, {"archive": {"write_mode": "replace_slice"}})
    return Ledger(store, tenant, dataset_id, routes["archive"])


def referenced(route: Ledger, delivery_id: UUID) -> int | None:
    return route.run(lambda tx: holdings.referenced(tx, route.read(delivery_id))).held.count


def replaced(route: Ledger, delivery_id: UUID) -> SliceHoldings:
    return route.run(lambda tx: holdings.replaced(tx, route.read(delivery_id)))


def there(*order_ids: int) -> SliceHoldings:
    keys = [str(each) for each in order_ids]
    return SliceHoldings(Holdings(len(keys), frozenset(keys)), {key: [f"{key}#0"] for key in keys})


def test_a_slice_never_delivered_has_nothing(warehouse: Ledger):
    assert referenced(warehouse, warehouse.seal(an_order(1001))) == 0


def test_the_records_applied_to_the_slice_are_there(warehouse: Ledger):
    warehouse.apply(warehouse.seal(an_order(1001), an_order(1002)))

    assert referenced(warehouse, warehouse.seal(an_order(1003))) == 2


def test_the_records_of_another_slice_are_not_counted(warehouse: Ledger):
    warehouse.apply(warehouse.seal(an_order(1001, day="2026-10-19")))

    assert referenced(warehouse, warehouse.seal(an_order(1002))) == 0


def test_a_replacing_route_that_never_delivered_the_slice_has_nothing(archive: Ledger):
    assert replaced(archive, archive.seal(an_order(1001))) == SliceHoldings(Holdings(0, frozenset()), {})


def test_a_replaced_slice_has_what_its_last_applied_delivery_sent(archive: Ledger):
    archive.apply(archive.seal(an_order(1001), an_order(1002)))

    assert replaced(archive, archive.seal(an_order(1003))) == there(1001, 1002)


def test_a_record_the_destination_refused_is_not_there(archive: Ledger):
    first = archive.started(archive.seal(an_order(1001), an_order(1002)))
    archive.finish_without(first, "1002")

    assert replaced(archive, archive.seal(an_order(1003))) == there(1001)


def test_a_delivery_that_was_not_applied_changes_nothing(archive: Ledger):
    archive.apply(archive.seal(an_order(1001)))
    skipped = archive.seal(an_order(1002))
    archive.run(lambda tx: operating.skip(tx, skipped, "not wanted"))

    assert replaced(archive, archive.seal(an_order(1003))) == there(1001)


def test_what_a_slice_has_is_not_known_once_its_answers_expired(archive: Ledger, database_url: str):
    first = archive.seal(an_order(1001))
    archive.apply(first)
    with psycopg.connect(database_url) as connection:
        connection.execute("DELETE FROM fcon.delivery_answer WHERE delivery_id = %s", [first])

    assert replaced(archive, archive.seal(an_order(1002))).held == Holdings(None)


def test_a_record_refused_with_an_answer_is_not_there(archive: Ledger):
    attempt = archive.started(archive.seal(an_order(1001)))
    [change] = archive.run(lambda tx: sending.block_changes(tx, attempt, 0)).changes
    archive.run(lambda tx: recording.block_done(tx, attempt, 0, [recording.Answer.to(change, "refused")]))
    archive.run(lambda tx: recording.finish(tx, attempt))

    assert replaced(archive, archive.seal(an_order(1002))).held.count == 0


def test_a_record_deleted_since_the_last_replacement_is_not_there(archive: Ledger):
    attempt = archive.started(archive.seal(an_order(1001), an_order(1002)))
    changes = archive.run(lambda tx: sending.block_changes(tx, attempt, 0)).changes
    archive.take_out(attempt, ToHold(kept_of(changes[0], op="delete", record=None)))
    archive.finish_without(attempt)
    caller = Caller(replace(archive.tenant, reason="gone"), Role.OPERATOR, may_decide_holds=True)
    [hold] = holds.list_holds(archive.store, caller)
    released = deciding.decide(archive.store, caller, hold.id, approve=True, reason="gone").made
    assert released is not None
    archive.finish_without(archive.started(released))

    assert replaced(archive, archive.seal(an_order(1003))) == there(1002)
