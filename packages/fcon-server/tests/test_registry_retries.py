"""Retrying a task of a version no longer installed (package-switch, design decision 6; spec: package-switch).

`fcon retry` of a task whose version the registry holds but no longer installs is refused, naming
the version; asked to, it runs on the package's switched-on version, which the task's audit record
shows. A version the registry does not hold (recorded by hand) retries as before.
"""

import threading
import time
from dataclasses import dataclass
from uuid import UUID

import psycopg
import pytest
from server_kit import a_delivery
from switch_kit import installed, operator, switched_on

from fcon_server.api.environment import Environment
from fcon_server.api.runs import retry
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.registry.removing import uninstall
from fcon_server.registry.retries import NotInstalledError
from fcon_server.store.context import Context
from fcon_server.store.tables import TASK
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

STAGING = Environment("staging")


@dataclass(frozen=True)
class _Task:
    id: UUID
    state: str
    package_version: str
    row_version: int


_FLOW = "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND name = 'shop-flows.orders-sync'"
_TASK = "SELECT id, state, package_version, row_version FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


@dataclass(frozen=True)
class _Id:
    id: UUID


def a_failed_delivery(store: Store, context: Context, version: str) -> _Task:
    """A failed deliver task of shop-flows' flow, on `version`."""
    with store.transaction(context) as tx:
        flow = tx.fetch_one(_Id, _FLOW)
        assert flow is not None
        task_id = add_task(
            tx, NewTask(kind="deliver", flow_id=flow.id, package_version=version, delivery_id=a_delivery(tx))
        )
        assert task_id is not None
        found = tx.fetch_one(_Task, _TASK, {"id": task_id})
        assert found is not None
        tx.update(TASK, {"id": task_id}, {"state": "failed"}, found.row_version)
    return task_of(store, context, task_id)


def task_of(store: Store, context: Context, task_id: UUID) -> _Task:
    with store.transaction(context) as tx:
        found = tx.fetch_one(_Task, _TASK, {"id": task_id})
    assert found is not None
    return found


@pytest.fixture
def uninstalled(store: Store, tenant: Context) -> _Task:
    """A failed deliver task of shop-flows 1.2, which was uninstalled once 1.3 was switched on."""
    installed(store, tenant, "1.2")
    switched_on(store, tenant, "1.2")
    failed = a_failed_delivery(store, tenant, "1.2")
    installed(store, tenant, "1.3")
    switched_on(store, tenant, "1.3")
    uninstall(store, operator(tenant), "shop-flows", "1.2")
    return failed


def test_a_retry_of_a_version_no_longer_installed_is_refused(store: Store, tenant: Context, uninstalled: _Task):
    with pytest.raises(NotInstalledError, match="shop-flows 1.2 is no longer installed"):
        retry(store, operator(tenant), STAGING, uninstalled.id, uninstalled.row_version)

    assert task_of(store, tenant, uninstalled.id).state == "failed"


def test_a_retry_asked_to_run_on_the_switched_on_version_runs_there(store: Store, tenant: Context, uninstalled: _Task):
    shown = retry(
        store, operator(tenant), STAGING, uninstalled.id, uninstalled.row_version, on_switched_on_version=True
    )

    task = task_of(store, tenant, uninstalled.id)
    assert (task.state, task.package_version, shown.state) == ("queued", "1.3", "queued")


def test_a_retry_of_an_installed_version_keeps_it(store: Store, tenant: Context):
    installed(store, tenant, "1.2")
    switched_on(store, tenant, "1.2")
    failed = a_failed_delivery(store, tenant, "1.2")

    retry(store, operator(tenant), STAGING, failed.id, failed.row_version, on_switched_on_version=True)

    assert task_of(store, tenant, failed.id).package_version == "1.2"


def test_a_retry_of_a_version_the_registry_does_not_hold_is_as_before(store: Store, tenant: Context):
    installed(store, tenant, "1.2")
    switched_on(store, tenant, "1.2")
    failed = a_failed_delivery(store, tenant, "0.9")  # recorded by hand in development, never published

    retry(store, operator(tenant), STAGING, failed.id, failed.row_version)

    assert task_of(store, tenant, failed.id).package_version == "0.9"


def test_a_retry_waits_for_an_uninstall_in_progress_and_is_refused_by_it(
    store: Store, tenant: Context, database_url: str
):
    """An uninstall that has locked its version and not committed yet: the retry must see what it commits."""
    installed(store, tenant, "1.2")
    switched_on(store, tenant, "1.2")
    failed = a_failed_delivery(store, tenant, "1.2")
    outcome: list[BaseException | None] = []

    def retried() -> None:
        try:
            retry(store, operator(tenant), STAGING, failed.id, failed.row_version)
            outcome.append(None)
        except NotInstalledError as err:
            outcome.append(err)

    with psycopg.connect(database_url) as uninstalling:
        uninstalling.execute(
            "UPDATE fcon.published_version SET installed_at = NULL WHERE tenant_id = %s AND version = '1.2'",
            [tenant.tenant_id],
        )
        thread = threading.Thread(target=retried)
        thread.start()
        time.sleep(0.5)  # the retry, unlocked, would be done by now
        uninstalling.commit()
    thread.join(10)

    assert len(outcome) == 1 and isinstance(outcome[0], NotInstalledError)
    assert task_of(store, tenant, failed.id).state == "failed"
