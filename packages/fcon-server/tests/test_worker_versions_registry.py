"""The registry behind a worker's hosting (package-switch, design decision 2): the versions to host, and their environments.

`hostable_versions` gives the tenant's installed versions that are switched on, the target of a
switch in progress, or used by a task not ended; `registry_source` builds a version's environment
from the registry, and writes a switch's outcome through `going_live`.
"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import pytest
from install_kit import a_stored_version
from switch_kit import installed, operator, state_of, switched_on

from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.registry.switching import switch
from fcon_server.store.context import Context
from fcon_server.store.tables import PACKAGE_STATE
from fcon_server.store.transaction import Store
from fcon_server.worker.installs import Installer
from fcon_server.worker.versions import HostableVersion, hostable_versions, registry_source

pytestmark = pytest.mark.database


@dataclass(frozen=True)
class _Id:
    id: UUID


def hosted(store: Store, context: Context) -> list[tuple[str, bool]]:
    return [(each.version, each.is_target) for each in hostable_versions(store, context)]


def test_the_switched_on_version_and_a_switchs_target_are_hosted(store: Store, tenant: Context):
    installed(store, tenant, "1.2")
    switched_on(store, tenant, "1.2")
    installed(store, tenant, "1.3")
    installed(store, tenant, "1.4")
    switch(store, operator(tenant), "shop-flows", "1.3")

    assert hosted(store, tenant) == [("1.2", False), ("1.3", True)]


def test_a_failed_switchs_target_is_not_hosted(store: Store, tenant: Context):
    installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")
    state = state_of(store, tenant)
    with store.transaction(tenant) as tx:
        tx.update(PACKAGE_STATE, {"id": state.id}, {"state": "failed"}, state.row_version)

    assert hosted(store, tenant) == []


def test_a_version_a_task_not_ended_uses_stays_hosted(store: Store, tenant: Context):
    installed(store, tenant, "1.2")
    switched_on(store, tenant, "1.2")
    with store.transaction(tenant) as tx:
        flow = tx.fetch_one(_Id, "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND kind = 'flow'")
        assert flow is not None
        run_id = add_run(tx, NewRun(flow_id=flow.id, started_by="hand", start_key="1"))
        add_task(tx, NewTask(kind="plan", flow_id=flow.id, package_version="1.2", run_id=run_id))
    installed(store, tenant, "1.3")
    switched_on(store, tenant, "1.3")

    assert hosted(store, tenant) == [("1.2", False), ("1.3", False)]


def test_an_installed_version_nothing_uses_is_not_hosted(store: Store, tenant: Context):
    installed(store, tenant, "1.3")

    assert hosted(store, tenant) == []


def test_another_tenants_versions_are_not_hosted(store: Store, tenant: Context, new_tenant: Callable[[], Context]):
    installed(store, tenant, "1.3")
    switched_on(store, tenant, "1.3")

    assert hosted(store, new_tenant()) == []


def test_a_versions_environment_is_built_from_the_registry(store: Store, tenant: Context, tmp_path: Path):
    version_id = a_stored_version(store, tenant, tmp_path / "built")
    version = HostableVersion(UUID(int=0), version_id, "shop-flows", "1.3", "", 1, is_target=False)

    site = registry_source(store, tenant, Installer(tmp_path / "cache")).site_of(version)

    assert (site / "shop_flows" / "datasets.py").is_file()


def test_the_source_takes_a_switch_live_and_counts_a_failed_start(store: Store, tenant: Context, tmp_path: Path):
    version_id = installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")
    [version] = hostable_versions(store, tenant)
    source = registry_source(store, tenant, Installer(tmp_path / "cache"))

    assert source.count_failed(version, "no free host slot") == 1
    assert source.take_live(version)
    assert state_of(store, tenant).live_version_id == version_id
