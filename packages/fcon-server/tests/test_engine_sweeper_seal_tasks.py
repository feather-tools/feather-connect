"""The sweeper adds the missing seal tasks of slices whose events wait (events-and-readiness, task 3.5; issue 42 round 3).

A switched-off flow's events wait with no seal task; once the flow is on again, the sweeper adds
the slice's task. It also adds one when a seal task was lost (failed) while events still wait.
A slice with a seal task open gets no second. The scan sees other tests' rows too, so each test
looks only at its own tenant's.
"""

from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

import psycopg
import pytest
from server_kit import PushedCatalog, a_pushed_catalog

from fcon_server.engine.sweeper import add_missing_seal_tasks
from fcon_server.events.claims import NO_LONGER_IN_CODE
from fcon_server.events.inbox import Event, pushed_dataset, store_events
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.syncing import SyncAsked, sync_records
from fcon_server.users.rights import Caller, Role

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

type SetSetting = Callable[[Context, UUID, str, str], None]


@dataclass(frozen=True)
class Task:
    state: str
    is_hosted: bool


def seal_tasks(store: Store, tenant: Context) -> list[Task]:
    with store.transaction(tenant) as tx:
        return tx.fetch_all(
            Task, "SELECT state, is_hosted FROM fcon.task WHERE tenant_id = %(tenant_id)s AND kind = 'seal' ORDER BY id"
        )


def pushed_with_an_event(store: Store, tenant: Context) -> PushedCatalog:
    """A dataset fed by events, its flow switched off, with one event waiting."""
    catalog = a_pushed_catalog(store, tenant)
    with store.transaction(tenant) as tx:
        store_events(tx, pushed_dataset(tx, catalog.dataset), [Event("evt-1", record={"order_id": 1001})])
    return catalog


def test_a_slice_whose_flow_is_on_again_gets_its_seal_task(store: Store, tenant: Context, set_setting: SetSetting):
    catalog = pushed_with_an_event(store, tenant)
    set_setting(tenant, catalog.flows["orders-copy"], "on", "on")

    add_missing_seal_tasks(store, tenant)

    assert seal_tasks(store, tenant) == [Task("queued", True)]


@dataclass(frozen=True)
class SetAside:
    state: str
    reason: str | None


def test_the_events_of_a_dataset_no_longer_in_the_code_are_set_aside_saying_so(
    store: Store, tenant: Context, set_setting: SetSetting, database_url: str
):
    catalog = pushed_with_an_event(store, tenant)
    set_setting(tenant, catalog.flows["orders-copy"], "on", "on")
    with psycopg.connect(database_url) as connection:  # a version without the dataset was installed
        connection.execute(
            "UPDATE fcon.catalog_entry SET is_in_code = false WHERE tenant_id = %s AND name = %s",
            [tenant.tenant_id, catalog.dataset],
        )

    add_missing_seal_tasks(store, tenant)

    with store.transaction(tenant) as tx:
        found = tx.fetch_all(
            SetAside,
            "SELECT e.state, r.reason FROM fcon.inbox_event AS e LEFT JOIN fcon.set_aside_record AS r"
            " ON r.tenant_id = %(tenant_id)s AND r.dataset_id = e.dataset_id AND r.key = e.key"
            " WHERE e.tenant_id = %(tenant_id)s",
        )
    assert (seal_tasks(store, tenant), found) == ([], [SetAside("set_aside", NO_LONGER_IN_CODE)])


def test_a_slice_whose_flow_is_still_off_gets_no_seal_task(store: Store, tenant: Context):
    pushed_with_an_event(store, tenant)

    add_missing_seal_tasks(store, tenant)

    assert seal_tasks(store, tenant) == []


def test_a_slice_whose_seal_task_was_lost_gets_another(
    store: Store, tenant: Context, set_setting: SetSetting, database_url: str
):
    catalog = a_pushed_catalog(store, tenant)
    set_setting(tenant, catalog.flows["orders-copy"], "on", "on")
    with store.transaction(tenant) as tx:
        store_events(tx, pushed_dataset(tx, catalog.dataset), [Event("evt-1", record={"order_id": 1001})])
    with psycopg.connect(database_url) as connection:
        connection.execute("UPDATE fcon.task SET state = 'failed' WHERE tenant_id = %s", [tenant.tenant_id])

    add_missing_seal_tasks(store, tenant)

    assert seal_tasks(store, tenant) == [Task("failed", True), Task("queued", True)]


def test_a_slice_with_its_seal_task_open_gets_no_second(store: Store, tenant: Context, set_setting: SetSetting):
    catalog = a_pushed_catalog(store, tenant)
    set_setting(tenant, catalog.flows["orders-copy"], "on", "on")
    with store.transaction(tenant) as tx:
        store_events(tx, pushed_dataset(tx, catalog.dataset), [Event("evt-1", record={"order_id": 1001})])

    add_missing_seal_tasks(store, tenant)

    assert seal_tasks(store, tenant) == [Task("queued", True)]


def test_a_slice_with_only_a_comparisons_seal_open_gets_its_event_seal(
    store: Store, tenant: Context, set_setting: SetSetting, database_url: str
):
    """A slice has one open seal task of each kind: a comparison's never takes its events (newest-version-wins, decision 5)."""
    catalog = a_pushed_catalog(store, tenant)
    set_setting(tenant, catalog.flows["orders-copy"], "on", "on")
    with store.transaction(tenant) as tx:
        store_events(tx, pushed_dataset(tx, catalog.dataset), [Event("evt-1", record={"order_id": 1001})])
    with psycopg.connect(database_url) as connection:  # the open seal is a comparison's
        connection.execute("UPDATE fcon.task SET is_hosted = false WHERE tenant_id = %s", [tenant.tenant_id])

    add_missing_seal_tasks(store, tenant)

    assert seal_tasks(store, tenant) == [Task("queued", False), Task("queued", True)]


@dataclass(frozen=True)
class Trigger:
    trigger: str


def test_a_syncs_slice_whose_flow_is_on_again_gets_manual_work(store: Store, tenant: Context, set_setting: SetSetting):
    """Sync-by-id, decision 2: a sync stored while its flow was off still goes first once it is on."""
    catalog = a_pushed_catalog(store, tenant, event_kind="trigger")
    sync_records(store, Caller(tenant, Role.OPERATOR), SyncAsked(catalog.dataset, ["1001"]))
    set_setting(tenant, catalog.flows["orders-copy"], "on", "on")

    add_missing_seal_tasks(store, tenant)

    with store.transaction(tenant) as tx:
        found = tx.fetch_all(Trigger, "SELECT trigger FROM fcon.task WHERE tenant_id = %(tenant_id)s AND kind = 'seal'")
    assert found == [Trigger("manual")]
