"""What started a delivery's task: the read that made its version (urgent-work-first; ADR 0056).

An event's change goes to the destinations as urgently as it was read. A route's deliveries of a slice
go in order, so an urgent one lends its trigger to those waiting in front of it, or it would wait for
work the flow runs last.
"""

from collections.abc import Callable
from dataclasses import asdict, dataclass
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb
from server_kit import Ledger, an_order

from fcon_sdk.core.partitions import Field, Scheme, slice_of_key
from fcon_server.data.reading import start_read
from fcon_server.data.versions import Dataset
from fcon_server.engine.runs import NewRun, add_run, start_run
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.engine.triggers import Trigger
from fcon_server.store.transaction import Transaction

pytestmark = pytest.mark.database


@dataclass(frozen=True)
class _Id:
    id: UUID


@dataclass(frozen=True)
class _Task:
    id: UUID
    state: str


@dataclass(frozen=True)
class _Started:
    trigger: Trigger


_FLOW = """
    SELECT flow.id FROM fcon.catalog_entry AS flow
    JOIN fcon.catalog_entry AS route ON route.tenant_id = flow.tenant_id AND route.package = flow.package
    WHERE flow.tenant_id = %(tenant_id)s AND route.tenant_id = %(tenant_id)s AND route.id = %(route_id)s
        AND flow.kind = 'flow'
"""
_PARKED = """
    SELECT id, state FROM fcon.task WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s
    ORDER BY created_at DESC, id DESC LIMIT 1
"""
_NEWEST = """
    SELECT trigger FROM fcon.task WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s
    ORDER BY created_at DESC, id DESC LIMIT 1
"""


def sealed(ledger: Ledger, trigger: Trigger, *orders: dict[str, object], dataset: Dataset | None = None) -> UUID:
    """Reads and seals the orders as a read task of `trigger` does, into `dataset` or the ledger's; gives the newest delivery."""

    def read_task(tx: Transaction) -> UUID:
        flow = tx.fetch_one(_Id, _FLOW, {"route_id": ledger.route_id})
        assert flow is not None
        run_id = add_run(tx, NewRun(flow.id, "backfill"))
        assert run_id is not None
        start_run(tx, run_id)
        task_id = add_task(tx, NewTask("read", flow.id, "1.0", run_id=run_id, trigger=trigger))
        assert task_id is not None
        return task_id

    read = start_read(ledger.store, ledger.tenant, dataset or ledger.dataset, read_id=ledger.run(read_task))
    read.add(list(orders))
    read.seal()
    return ledger.deliveries()[-1]


def started_by(ledger: Ledger, delivery_id: UUID) -> Trigger:
    """The trigger of the delivery's newest deliver task."""
    found = ledger.run(lambda tx: tx.fetch_one(_Started, _NEWEST, {"delivery_id": delivery_id}))
    assert found is not None
    return found.trigger


@pytest.mark.parametrize("trigger", ["manual", "event", "poll", "comparison"])
def test_a_delivery_is_started_by_what_started_its_read(warehouse: Ledger, trigger: Trigger):
    assert started_by(warehouse, sealed(warehouse, trigger, an_order(1))) == trigger


def test_a_delivery_of_a_read_by_no_task_counts_as_a_polls(warehouse: Ledger):
    assert started_by(warehouse, warehouse.seal(an_order(1))) == "poll"


def test_a_delivery_tried_again_keeps_what_started_it(warehouse: Ledger, force_task: Callable[..., None]):
    delivery_id = sealed(warehouse, "event", an_order(1))
    warehouse.move(delivery_id, "applying", "failed")
    tasks = "SELECT id FROM fcon.task WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s"
    for task in warehouse.run(lambda tx: tx.fetch_all(_Id, tasks, {"id": delivery_id})):
        force_task(warehouse.tenant, task.id, state="failed")

    warehouse.move(delivery_id, "waiting")

    assert started_by(warehouse, delivery_id) == "event"


def test_a_delivery_tried_again_takes_the_urgency_of_one_waiting_behind_it(
    warehouse: Ledger, force_task: Callable[..., None]
):
    in_front = sealed(warehouse, "comparison", an_order(1))
    warehouse.move(in_front, "applying", "failed")
    tasks = "SELECT id FROM fcon.task WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s"
    for task in warehouse.run(lambda tx: tx.fetch_all(_Id, tasks, {"id": in_front})):
        force_task(warehouse.tenant, task.id, state="failed")
    sealed(warehouse, "event", an_order(1, amount="99.00"))

    warehouse.move(in_front, "waiting")

    assert started_by(warehouse, in_front) == "event"


def test_an_events_delivery_lends_its_urgency_to_those_in_front_of_it(warehouse: Ledger):
    in_front = sealed(warehouse, "comparison", an_order(1))

    sealed(warehouse, "event", an_order(1, amount="99.00"))

    assert started_by(warehouse, in_front) == "event"


def test_a_delivery_lent_urgency_while_parked_on_the_budget_is_queued_to_try_the_urgent_share(
    warehouse: Ledger, force_task: Callable[..., None]
):
    in_front = sealed(warehouse, "comparison", an_order(1))
    parked = warehouse.run(lambda tx: tx.fetch_one(_Task, _PARKED, {"delivery_id": in_front}))
    assert parked is not None
    force_task(warehouse.tenant, parked.id, state="waiting", waiting_reason="budget", waits_for_budget="shop")

    sealed(warehouse, "event", an_order(1, amount="99.00"))

    now = warehouse.run(lambda tx: tx.fetch_one(_Task, _PARKED, {"delivery_id": in_front}))
    assert now is not None and now.state == "queued"


def test_a_scheduled_delivery_lends_nothing(warehouse: Ledger):
    in_front = sealed(warehouse, "comparison", an_order(1))

    sealed(warehouse, "poll", an_order(1, amount="99.00"))

    assert started_by(warehouse, in_front) == "comparison"


def test_a_delivery_of_another_slice_is_lent_the_urgency_where_slices_apply_one_at_a_time(warehouse: Ledger):
    """It waits for that one too (several-triggers, decision 5), so it lends to it as to its own slice's."""
    elsewhere = sealed(warehouse, "comparison", an_order(1, day="2026-10-17"))

    sealed(warehouse, "event", an_order(2))

    assert started_by(warehouse, elsewhere) == "event"


def test_a_delivery_of_another_slice_of_a_dataset_split_by_key_hash_is_lent_nothing(warehouse: Ledger):
    """Its slices send side by side: a record never changes slice there."""
    by_hash = Scheme((Field("bucket", "bucket", "", 4),))
    with warehouse.store.transaction(warehouse.tenant) as tx:
        tx.execute(
            "UPDATE fcon.catalog_definition SET definition = jsonb_set(definition, '{partition}', %(partition)s)"
            " WHERE tenant_id = %(tenant_id)s AND entry_id = %(id)s",
            {"partition": Jsonb([asdict(each) for each in by_hash.fields]), "id": warehouse.dataset_id},
        )
    dataset = Dataset(warehouse.dataset_id, "order_id", by_hash)
    elsewhere = sealed(warehouse, "comparison", an_order(1), dataset=dataset)
    other_bucket = next(
        number for number in range(2, 50) if slice_of_key(by_hash, str(number)) != slice_of_key(by_hash, "1")
    )

    sealed(warehouse, "event", an_order(other_bucket), dataset=dataset)

    assert started_by(warehouse, elsewhere) == "comparison"


def test_an_events_delivery_of_a_moved_record_lends_its_urgency_to_the_old_slices_in_front_of_it(warehouse: Ledger):
    """It waits for those too (ADR 0061 point 4), so it lends to them as to its own slice's."""
    old_slice = sealed(warehouse, "comparison", an_order(1))

    sealed(warehouse, "event", an_order(1, day="2026-10-19", amount="99.00"))

    assert started_by(warehouse, old_slice) == "event"


def test_a_delivery_tried_again_takes_the_urgency_of_a_moved_records_delivery_waiting_behind_it(
    warehouse: Ledger, force_task: Callable[..., None]
):
    old_slice = sealed(warehouse, "comparison", an_order(1))
    warehouse.move(old_slice, "applying", "failed")
    tasks = "SELECT id FROM fcon.task WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s"
    for task in warehouse.run(lambda tx: tx.fetch_all(_Id, tasks, {"id": old_slice})):
        force_task(warehouse.tenant, task.id, state="failed")
    sealed(warehouse, "event", an_order(1, day="2026-10-19", amount="99.00"))

    warehouse.move(old_slice, "waiting")

    assert started_by(warehouse, old_slice) == "event"
