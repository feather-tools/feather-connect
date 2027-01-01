"""Deliver tasks made with deliveries (engine-tasks, decision 5): every delivery that may go has an open deliver task.

A delivery made waiting, and one moved to waiting or reversing, gets a deliver task naming it,
its route's flow and the route's package version, in the transaction that makes or moves it. The
engine's unique rule (one open task per delivery) makes a second one a no-op.
"""

from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

import pytest
from server_kit import Ledger, a_catalog, an_order

from fcon_server.store.context import Context
from fcon_server.store.transaction import Store, Transaction

pytestmark = pytest.mark.database


@dataclass(frozen=True)
class DeliverTask:
    flow_id: UUID
    package_version: str
    state: str


@dataclass(frozen=True)
class Id:
    id: UUID


_TASKS = """
    SELECT flow_id, package_version, state FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND kind = 'deliver' AND delivery_id = %(delivery_id)s
    ORDER BY created_at, id
"""
_TASK_IDS = """
    SELECT id FROM fcon.task WHERE tenant_id = %(tenant_id)s AND kind = 'deliver' AND delivery_id = %(delivery_id)s
"""
_FLOW = "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND kind = 'flow' AND name = %(name)s"
_PACKAGE = "SELECT package FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


@dataclass(frozen=True)
class Package:
    package: str


def deliver_tasks(ledger: Ledger, delivery_id: UUID) -> list[DeliverTask]:
    return ledger.run(lambda tx: tx.fetch_all(DeliverTask, _TASKS, {"delivery_id": delivery_id}))


def flow_of(ledger: Ledger) -> UUID:
    """The id of the flow the route is in, `<package>.orders-copy`."""

    def find(tx: Transaction) -> UUID:
        package = tx.fetch_one(Package, _PACKAGE, {"id": ledger.route_id})
        assert package is not None
        flow = tx.fetch_one(Id, _FLOW, {"name": f"{package.package}.orders-copy"})
        assert flow is not None
        return flow.id

    return ledger.run(find)


def end_tasks(ledger: Ledger, delivery_id: UUID, force_task: Callable[..., None]) -> None:
    """Ends the delivery's deliver tasks done, as a worker would."""
    for task in ledger.run(lambda tx: tx.fetch_all(Id, _TASK_IDS, {"delivery_id": delivery_id})):
        force_task(ledger.tenant, task.id, state="done")


def test_a_delivery_made_waiting_gets_a_deliver_task_of_its_routes_flow_and_version(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1))

    assert deliver_tasks(warehouse, delivery_id) == [DeliverTask(flow_of(warehouse), "1.0", "queued")]


def test_a_delivery_of_a_route_needing_approval_gets_a_deliver_task_to_be_judged_by(store: Store, tenant: Context):
    dataset_id, routes = a_catalog(store, tenant, {"warehouse": {"settings": {"approval": "every-delivery"}}})
    warehouse = Ledger(store, tenant, dataset_id, routes["warehouse"])

    delivery_id = warehouse.seal(an_order(1))

    assert [task.state for task in deliver_tasks(warehouse, delivery_id)] == ["queued"]


def test_a_held_delivery_let_go_gets_a_deliver_task(warehouse: Ledger, force_task: Callable[..., None]):
    delivery_id = warehouse.seal(an_order(1))
    warehouse.hold_whole(delivery_id)
    end_tasks(warehouse, delivery_id, force_task)

    warehouse.move(delivery_id, "waiting")

    assert [task.state for task in deliver_tasks(warehouse, delivery_id)] == ["done", "queued"]


def test_a_failed_delivery_moved_to_waiting_gets_a_new_deliver_task(warehouse: Ledger, force_task: Callable[..., None]):
    delivery_id = warehouse.seal(an_order(1))
    warehouse.move(delivery_id, "applying", "failed")
    end_tasks(warehouse, delivery_id, force_task)

    warehouse.move(delivery_id, "waiting")

    assert [task.state for task in deliver_tasks(warehouse, delivery_id)] == ["done", "queued"]


def test_a_delivery_back_to_waiting_while_its_task_is_open_keeps_that_task(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1))

    warehouse.move(delivery_id, "applying", "failed", "waiting")

    assert [task.state for task in deliver_tasks(warehouse, delivery_id)] == ["queued"]


def test_an_applied_delivery_moved_to_reversing_gets_a_deliver_task(warehouse: Ledger, force_task: Callable[..., None]):
    delivery_id = warehouse.seal(an_order(1))
    warehouse.apply(delivery_id)
    end_tasks(warehouse, delivery_id, force_task)

    warehouse.move(delivery_id, "reversing")

    assert [task.state for task in deliver_tasks(warehouse, delivery_id)] == ["done", "queued"]
