"""Storing a sync by id (sync-by-id, design decisions 1, 2 and 5, § Threats; ADR 0060).

The ids are checked at the edge, the dataset must take events and fetch by key, a force push needs
a reason and goes to the dataset's own routes. The request is audited, each id becomes a manual
trigger event in its slice, and a sync sent twice with its id is stored once.
"""

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, Literal
from uuid import UUID

import psycopg
import pytest
from server_kit import PushedCatalog, a_catalog, a_pushed_catalog

from fcon_server.events.inbox import Event, pushed_dataset, store_events
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store
from fcon_server.syncing import SyncAsked, SyncRefusedError, SyncStarted, ids_from_text, start_sync, sync_records
from fcon_server.users.rights import RIGHTS, Action, Caller, NotAllowedError, Role

pytestmark = pytest.mark.database

type SetSetting = Callable[[Context, UUID, str, str], None]

REASON = "the warehouse lost it"


@pytest.fixture
def shop(store: Store, tenant: Context, set_setting: SetSetting) -> PushedCatalog:
    """A dataset of trigger events, which its source fetches by key, with two routes and its flow switched on."""
    catalog = a_pushed_catalog(store, tenant, event_kind="trigger", routes=("warehouse", "crm"))
    set_setting(tenant, catalog.flows["orders-copy"], "on", "on")
    return catalog


def operator(context: Context, reason: str | None = None) -> Caller:
    return Caller(replace(context, reason=reason), Role.OPERATOR)


def sync(store: Store, context: Context, catalog: PushedCatalog, *ids: str, **more: Any) -> SyncStarted:
    reason = more.pop("reason", None)
    return sync_records(store, operator(context, reason), SyncAsked(catalog.dataset, list(ids), **more))


def route(catalog: PushedCatalog, name: str) -> str:
    return catalog.dataset.split(".")[0] + "." + name


@dataclass(frozen=True)
class Waiting:
    event_id: str
    key: str
    kind: str
    sync_request_id: UUID | None


_WAITING = """
    SELECT event_id, key, kind, sync_request_id FROM fcon.inbox_event
    WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s AND state = 'waiting'
    ORDER BY event_id
"""


def waiting(store: Store, context: Context, catalog: PushedCatalog) -> list[Waiting]:
    with store.transaction(context) as tx:
        return tx.fetch_all(Waiting, _WAITING, {"dataset_id": catalog.dataset_id})


def syncs(database_url: str, catalog: PushedCatalog) -> list[tuple[Any, ...]]:
    with psycopg.connect(database_url) as connection:
        return connection.execute(
            "SELECT keys, is_force, reason FROM fcon.sync_request WHERE dataset_id = %s ORDER BY created_at",
            (catalog.dataset_id,),
        ).fetchall()


def ticked(database_url: str, started: SyncStarted) -> set[UUID]:
    with psycopg.connect(database_url) as connection:
        rows = connection.execute(
            "SELECT route_id FROM fcon.sync_route WHERE sync_request_id = %s", (started.id,)
        ).fetchall()
    return {row[0] for row in rows}


# -- the ids, as a page gives them ------------------------------------------------------------------


def test_ids_given_as_text_are_split_by_spaces_commas_and_lines():
    assert ids_from_text(" 1001, 1002\n1003\t 1004,,") == ["1001", "1002", "1003", "1004"]


# -- the right --------------------------------------------------------------------------------------


def test_syncing_records_is_for_operators_and_up():
    assert RIGHTS[Action.SYNC_RECORDS] is Role.OPERATOR


def test_a_viewers_sync_is_refused(store: Store, tenant: Context, shop: PushedCatalog):
    with pytest.raises(NotAllowedError):
        sync_records(store, Caller(tenant, Role.VIEWER), SyncAsked(shop.dataset, ["1001"]))


# -- the ids' checks --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ids", "problem"),
    [
        ([], "give at least one id"),
        ([str(n) for n in range(101)], "give at most 100 ids: split the list"),
        (["1001", ""], "an id is 1 to 200 characters"),
        (["x" * 201], "an id is 1 to 200 characters"),
        (["10\x0001"], "an id holds a NUL character"),
    ],
    ids=["none", "101", "empty", "too-long", "nul"],
)
def test_ids_breaking_a_rule_are_refused(
    store: Store, tenant: Context, shop: PushedCatalog, database_url: str, ids: list[str], problem: str
):
    with pytest.raises(SyncRefusedError, match=problem):
        sync(store, tenant, shop, *ids)

    assert syncs(database_url, shop) == []


def test_duplicate_ids_are_dropped_in_order(store: Store, tenant: Context, shop: PushedCatalog):
    started = sync(store, tenant, shop, "1002", "1001", "1002")

    assert started.keys == ("1002", "1001")


def test_a_hundred_ids_are_taken(store: Store, tenant: Context, shop: PushedCatalog):
    started = sync(store, tenant, shop, *[str(n) for n in range(100)])

    assert len(started.keys) == 100


# -- the dataset ------------------------------------------------------------------------------------


def test_a_dataset_not_in_the_catalog_is_refused(store: Store, tenant: Context):
    with pytest.raises(SyncRefusedError, match="no dataset shop.nothing"):
        sync_records(store, operator(tenant), SyncAsked("shop.nothing", ["1001"]))


def test_a_dataset_not_fed_by_events_is_refused(store: Store, tenant: Context):
    dataset_id, _ = a_catalog(store, tenant, {})
    with store.transaction(tenant) as tx:
        name = tx.fetch_one(
            Name,
            "SELECT name FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": dataset_id},
        )
    assert name is not None

    with pytest.raises(SyncRefusedError, match="sync by id needs a dataset fed by events whose source fetches by key"):
        sync_records(store, operator(tenant), SyncAsked(name.name, ["1001"]))


@dataclass(frozen=True)
class Name:
    name: str


def test_a_dataset_whose_events_carry_their_records_is_refused(store: Store, tenant: Context):
    full = a_pushed_catalog(store, tenant, event_kind="full")

    with pytest.raises(SyncRefusedError, match="sync by id needs a dataset fed by events whose source fetches by key"):
        sync(store, tenant, full, "1001")


@pytest.mark.parametrize("trigger", ["pushes", "compare"])
def test_a_polled_dataset_that_takes_events_by_key_is_synced(
    store: Store, tenant: Context, set_setting: SetSetting, trigger: Literal["pushes", "compare"]
):
    """A polled dataset whose webhooks or comparison take events by key is synced as a pushed one (#207 decision 6)."""
    polled = a_pushed_catalog(store, tenant, event_kind="trigger", polled_with=trigger)
    set_setting(tenant, polled.flows["orders-copy"], "on", "on")

    started = sync(store, tenant, polled, "1001")

    assert waiting(store, tenant, polled) == [Waiting(f"fcon-sync-{started.id}-1", "1001", "trigger", started.id)]


# -- the force push ---------------------------------------------------------------------------------


@pytest.mark.parametrize("reason", [None, "  "], ids=["none", "blank"])
def test_a_force_push_without_a_reason_is_refused(
    store: Store, tenant: Context, shop: PushedCatalog, database_url: str, reason: str | None
):
    with pytest.raises(SyncRefusedError, match="a force push needs a reason"):
        sync(store, tenant, shop, "1001", force=True, reason=reason)

    assert syncs(database_url, shop) == []


@pytest.mark.parametrize("reason", ["x" * 501, "lost\nit"], ids=["too-long", "control"])
def test_a_reason_that_is_not_plain_text_is_refused(store: Store, tenant: Context, shop: PushedCatalog, reason: str):
    with pytest.raises(SyncRefusedError, match="a reason is at most 500 characters"):
        sync(store, tenant, shop, "1001", force=True, reason=reason)


def test_a_force_push_is_kept_with_its_reason(store: Store, tenant: Context, shop: PushedCatalog, database_url: str):
    sync(store, tenant, shop, "1001", force=True, reason=REASON)

    assert syncs(database_url, shop) == [(["1001"], True, REASON)]


def test_a_force_push_naming_no_route_goes_to_every_route(
    store: Store, tenant: Context, shop: PushedCatalog, database_url: str
):
    started = sync(store, tenant, shop, "1001", force=True, reason=REASON)

    assert ticked(database_url, started) == set(shop.routes.values())


def test_a_force_push_goes_to_the_routes_named(store: Store, tenant: Context, shop: PushedCatalog, database_url: str):
    started = sync(store, tenant, shop, "1001", force=True, reason=REASON, routes=[route(shop, "warehouse")])

    assert ticked(database_url, started) == {shop.routes["warehouse"]}


def test_a_force_push_takes_a_routes_local_name(store: Store, tenant: Context, shop: PushedCatalog, database_url: str):
    started = sync(store, tenant, shop, "1001", force=True, reason=REASON, routes=["warehouse"])

    assert ticked(database_url, started) == {shop.routes["warehouse"]}


def test_a_route_not_the_datasets_is_refused(store: Store, tenant: Context, shop: PushedCatalog):
    with pytest.raises(SyncRefusedError, match="shop.elsewhere is not a route of"):
        sync(store, tenant, shop, "1001", force=True, reason=REASON, routes=["shop.elsewhere"])


def test_a_sync_that_is_no_force_push_ticks_no_route(
    store: Store, tenant: Context, shop: PushedCatalog, database_url: str
):
    started = sync(store, tenant, shop, "1001", routes=[route(shop, "warehouse")])

    assert ticked(database_url, started) == set()


# -- what is stored ---------------------------------------------------------------------------------


def test_each_id_waits_as_a_trigger_event_of_the_sync(store: Store, tenant: Context, shop: PushedCatalog):
    started = sync(store, tenant, shop, "1002", "1001")

    assert waiting(store, tenant, shop) == [
        Waiting(f"fcon-sync-{started.id}-1", "1002", "trigger", started.id),
        Waiting(f"fcon-sync-{started.id}-2", "1001", "trigger", started.id),
    ]


@dataclass(frozen=True)
class SealTask:
    trigger: str
    starts_in: timedelta


_SEAL_TASKS = """
    SELECT t.trigger, t.not_before - statement_timestamp() AS starts_in FROM fcon.task t
    JOIN fcon.partition p ON p.tenant_id = t.tenant_id AND p.id = t.partition_id
    WHERE t.tenant_id = %(tenant_id)s AND p.tenant_id = %(tenant_id)s AND t.kind = 'seal'
        AND t.state = 'queued' AND p.dataset_id = %(dataset_id)s
"""


def seal_tasks(store: Store, context: Context, catalog: PushedCatalog) -> list[SealTask]:
    with store.transaction(context) as tx:
        return tx.fetch_all(SealTask, _SEAL_TASKS, {"dataset_id": catalog.dataset_id})


def test_the_slices_seal_task_is_manual_work_starting_now(store: Store, tenant: Context, shop: PushedCatalog):
    sync(store, tenant, shop, "1001")

    [task] = seal_tasks(store, tenant, shop)
    assert (task.trigger, task.starts_in <= timedelta(0)) == ("manual", True)


def test_the_queued_seal_task_of_an_events_slice_is_raised_to_manual_work_starting_now(
    store: Store, tenant: Context, shop: PushedCatalog
):
    with store.transaction(tenant) as tx:
        store_events(tx, pushed_dataset(tx, shop.dataset), [Event("evt-1", key="1001")])

    sync(store, tenant, shop, "1001")

    [task] = seal_tasks(store, tenant, shop)
    assert (task.trigger, task.starts_in <= timedelta(0)) == ("manual", True)


def test_the_sync_is_audited_with_its_ids_and_reason(
    store: Store, tenant: Context, shop: PushedCatalog, database_url: str
):
    started = sync(store, tenant, shop, "1001", force=True, reason=REASON)

    with psycopg.connect(database_url) as connection:
        records = connection.execute(
            "SELECT row_key, reason, after->'keys' FROM fcon.audit"
            " WHERE tenant_id = %s AND table_name = 'fcon.sync_request' AND action = 'insert'",
            (tenant.tenant_id,),
        ).fetchall()
    assert records == [(str(started.id), REASON, ["1001"])]


def test_a_sync_sent_twice_with_its_id_is_stored_once(
    store: Store, tenant: Context, shop: PushedCatalog, database_url: str
):
    request_id = new_id()
    first = sync(store, tenant, shop, "1001", request_id=request_id)

    again = sync(store, tenant, shop, "1001", request_id=request_id)

    assert (again.id, again.is_new, len(syncs(database_url, shop)), len(waiting(store, tenant, shop))) == (
        first.id,
        False,
        1,
        1,
    )


def test_a_sync_sent_twice_at_once_is_stored_once(store: Store, tenant: Context, shop: PushedCatalog):
    request_id = new_id()
    asked = SyncAsked(shop.dataset, ["1001"], request_id=request_id)
    second: list[SyncStarted] = []
    with store.transaction(tenant) as tx:
        first = start_sync(tx, asked, None)
        racing = threading.Thread(target=lambda: second.append(sync_records(store, operator(tenant), asked)))
        racing.start()
        time.sleep(1)  # the second waits on the first's row, not yet committed

    racing.join(timeout=30)
    assert (second[0].id, second[0].is_new) == (first.id, False)


def test_a_sync_id_of_another_dataset_is_refused(store: Store, tenant: Context, shop: PushedCatalog):
    other = a_pushed_catalog(store, tenant, event_kind="trigger")
    request_id = new_id()
    sync(store, tenant, shop, "1001", request_id=request_id)

    with pytest.raises(SyncRefusedError, match="the sync id names a sync of another dataset"):
        sync(store, tenant, other, "1001", request_id=request_id)


def test_a_sync_id_of_another_tenant_is_its_own(
    store: Store, tenant: Context, shop: PushedCatalog, new_tenant: Callable[[], Context], set_setting: SetSetting
):
    request_id = new_id()
    sync(store, tenant, shop, "1001", request_id=request_id)
    other = new_tenant()
    theirs = a_pushed_catalog(store, other, event_kind="trigger")

    started = sync(store, other, theirs, "1001", request_id=request_id)

    assert started.is_new


def test_the_log_line_names_the_count_never_an_id(
    store: Store, tenant: Context, shop: PushedCatalog, caplog: pytest.LogCaptureFixture
):
    with caplog.at_level(logging.INFO, logger="fcon.syncing"):
        started = sync(store, tenant, shop, "secret-order-1001", force=True, reason=REASON)

    [line] = [record.getMessage() for record in caplog.records if record.name == "fcon.syncing"]
    assert (str(started.id) in line, "1 id" in line, "force push" in line, "secret-order" in line) == (
        True,
        True,
        True,
        False,
    )
