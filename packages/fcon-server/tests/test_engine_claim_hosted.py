"""A worker's claim (engine-workers, design decision 5): only tasks of the package versions it hosts, of its kinds.

A worker passes the (package, version) pairs it hosts, the package being the task's flow's in the
catalog, and the kinds it runs. A claim given neither takes any task, as the engine's own tests
claim. Every test starts with no other tenant's task queued (`empty_queue`).
"""

from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

import pytest
from server_kit import a_delivery

from fcon_server.engine.claims import claim
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.settings import default_settings
from fcon_server.engine.tasks import NewTask, TaskKind, add_task
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

SETTINGS = default_settings()


@dataclass(frozen=True)
class Package:
    package: str


def package_of(store: Store, tenant: Context, flow_id: UUID) -> str:
    with store.transaction(tenant) as tx:
        found = tx.fetch_one(
            Package,
            "SELECT package FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": flow_id},
        )
    assert found is not None
    return found.package


def add_deliver(store: Store, tenant: Context, flow_id: UUID, version: str) -> UUID:
    with store.transaction(tenant) as tx:
        task_id = add_task(
            tx, NewTask(kind="deliver", flow_id=flow_id, package_version=version, delivery_id=a_delivery(tx))
        )
    assert task_id is not None
    return task_id


def test_a_claim_for_hosted_versions_leaves_tasks_of_other_versions(store: Store, tenant: Context, flow_id: UUID):
    add_deliver(store, tenant, flow_id, "2.0")
    wanted = add_deliver(store, tenant, flow_id, "1.0")

    with store.transaction(tenant) as tx:
        claimed = claim(tx, SETTINGS, hosted=[(package_of(store, tenant, flow_id), "1.0")])

    assert claimed is not None
    assert claimed.id == wanted


def test_a_claim_for_some_kinds_leaves_tasks_of_other_kinds(store: Store, tenant: Context, flow_id: UUID):
    add_deliver(store, tenant, flow_id, "1.0")

    with store.transaction(tenant) as tx:
        claimed = claim(tx, SETTINGS, hosted=[(package_of(store, tenant, flow_id), "1.0")], kinds=["read"])

    assert claimed is None


def add_run_task(store: Store, tenant: Context, flow_id: UUID, kind: TaskKind, partition_id: UUID) -> UUID:
    """A run of the flow with one task of `kind` on version 1.0; the task's id."""
    with store.transaction(tenant) as tx:
        run_id = add_run(tx, NewRun(flow_id=flow_id, started_by="backfill"))
        partition = None if kind == "plan" else partition_id  # a plan takes its run only
        task_id = add_task(tx, NewTask(kind, flow_id, "1.0", run_id=run_id, partition_id=partition))
    assert task_id is not None
    return task_id


@pytest.mark.parametrize("kind", ["plan", "seal"])
def test_a_plan_or_seal_task_is_claimed_by_a_worker_hosting_none_of_its_versions(
    store: Store, tenant: Context, flow_id: UUID, new_partition: Callable[[Context], UUID], kind: TaskKind
):
    wanted = add_run_task(store, tenant, flow_id, kind, new_partition(tenant))

    with store.transaction(tenant) as tx:
        claimed = claim(tx, SETTINGS, hosted=[])

    assert claimed is not None
    assert claimed.id == wanted


def test_a_read_task_is_left_by_a_worker_hosting_none_of_its_versions(
    store: Store, tenant: Context, flow_id: UUID, new_partition: Callable[[Context], UUID]
):
    add_run_task(store, tenant, flow_id, "read", new_partition(tenant))

    with store.transaction(tenant) as tx:
        claimed = claim(tx, SETTINGS, hosted=[("another-package", "1.0")])

    assert claimed is None


def add_hosted_seal(store: Store, tenant: Context, flow_id: UUID, partition_id: UUID) -> UUID:
    """A run of the flow with one hosted seal task of a pushed slice, on version 1.0; the task's id."""
    with store.transaction(tenant) as tx:
        run_id = add_run(tx, NewRun(flow_id=flow_id, started_by="backfill"))
        task_id = add_task(
            tx, NewTask("seal", flow_id, "1.0", run_id=run_id, partition_id=partition_id, is_hosted=True)
        )
    assert task_id is not None
    return task_id


def test_a_hosted_seal_task_is_left_by_a_worker_hosting_none_of_its_versions(
    store: Store, tenant: Context, flow_id: UUID, new_partition: Callable[[Context], UUID]
):
    add_hosted_seal(store, tenant, flow_id, new_partition(tenant))

    with store.transaction(tenant) as tx:
        claimed = claim(tx, SETTINGS, hosted=[(package_of(store, tenant, flow_id), "2.0")])

    assert claimed is None


def test_a_hosted_seal_task_is_claimed_hosted_by_a_worker_hosting_its_version(
    store: Store, tenant: Context, flow_id: UUID, new_partition: Callable[[Context], UUID]
):
    wanted = add_hosted_seal(store, tenant, flow_id, new_partition(tenant))

    with store.transaction(tenant) as tx:
        claimed = claim(tx, SETTINGS, hosted=[(package_of(store, tenant, flow_id), "1.0")])

    assert claimed is not None
    assert (claimed.id, claimed.is_hosted) == (wanted, True)


def test_a_claim_for_one_tenants_hosted_versions_leaves_another_tenants_task_of_the_same_name(
    store: Store, tenant: Context, new_tenant: Callable[[], Context], new_flow: Callable[[Context], UUID]
):
    """package-switch, design decision 2: two tenants may hold the same package and number with other code."""
    other = new_tenant()
    other_flow = new_flow(other)
    add_deliver(store, other, other_flow, "1.0")

    with store.transaction(tenant) as tx:
        claimed = claim(
            tx, SETTINGS, hosted=[(package_of(store, other, other_flow), "1.0")], hosted_tenant=tenant.tenant_id
        )

    assert claimed is None
