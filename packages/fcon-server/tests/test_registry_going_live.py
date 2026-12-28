"""A worker's writes on a switch in progress (package-switch, design decisions 1, 3 and 4).

`take_live` makes the target the switched-on version, at the state row's version it read: the
catalog's entries move to it, the unstarted tasks of a flow it no longer has are cancelled, and
it has served. `count_failed_start` counts a failed start, marking the switch failed at the tenth. A target the
catalog refuses when its entries move (a webhook secret another package's dataset in the code
names) fails the switch at once, with why.
"""

import json
from typing import Any
from uuid import UUID

import psycopg
import pytest
from switch_kit import definitions_of, installed, operator, state_of, switched_on

from fcon_server.catalog.definitions import read_definitions
from fcon_server.catalog.recording import record
from fcon_server.engine.operators import cancel_task
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.registry import going_live
from fcon_server.registry.going_live import MOST_FAILED_STARTS, count_failed_start, take_live
from fcon_server.registry.switching import switch
from fcon_server.store.context import Context
from fcon_server.store.tables import OPERATOR_SETTING, PACKAGE_STATE
from fcon_server.store.transaction import Store, Transaction

pytestmark = pytest.mark.database

TWO_FLOWS = [{"name": "shop-flows.orders-sync"}, {"name": "shop-flows.returns-sync"}]
NEW_FLOW = [{"name": "shop-flows.orders-sync"}, {"name": "shop-flows.stock-sync"}]


def flows(database_url: str, context: Context) -> list[tuple[object, ...]]:
    with psycopg.connect(database_url) as connection:
        return connection.execute(
            "SELECT e.name, v.version, e.is_in_code, coalesce(s.value, 'off') FROM fcon.catalog_entry e"
            " JOIN fcon.package_version v ON v.tenant_id = e.tenant_id AND v.id = e.package_version_id"
            " LEFT JOIN fcon.operator_setting s ON s.tenant_id = e.tenant_id AND s.entry_id = e.id AND s.setting = 'on'"
            " WHERE e.tenant_id = %s ORDER BY e.name",
            [context.tenant_id],
        ).fetchall()


def entry_of(database_url: str, context: Context, name: str) -> UUID:
    with psycopg.connect(database_url) as connection:
        found = connection.execute(
            "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %s AND name = %s", [context.tenant_id, name]
        ).fetchone()
    assert found is not None
    assert isinstance(found[0], UUID)
    return found[0]


def served_at(database_url: str, version_id: object) -> object:
    with psycopg.connect(database_url) as connection:
        found = connection.execute(
            "SELECT first_served_at FROM fcon.published_version WHERE id = %s", [version_id]
        ).fetchone()
    assert found is not None
    return found[0]


def task_states(database_url: str, context: Context) -> list[object]:
    with psycopg.connect(database_url) as connection:
        rows = connection.execute(
            "SELECT state FROM fcon.task WHERE tenant_id = %s ORDER BY created_at", [context.tenant_id]
        ).fetchall()
    return [row[0] for row in rows]


def on(store: Store, context: Context, entry_id: UUID) -> None:
    with store.transaction(context) as tx:
        tx.insert(OPERATOR_SETTING, {"entry_id": entry_id, "setting": "on", "value": "on"})


def test_a_first_switch_brings_the_versions_flows_into_the_code_off(store: Store, tenant: Context, database_url: str):
    version_id = installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")
    state = state_of(store, tenant)

    assert take_live(store, tenant, state.package_id, version_id)

    assert flows(database_url, tenant) == [("shop-flows.orders-sync", "1.3", True, "off")]
    after = state_of(store, tenant)
    assert (after.live_version_id, after.target_version_id, after.state, after.started_at) == (
        version_id,
        None,
        "none",
        None,
    )
    assert served_at(database_url, version_id) is not None


def test_flows_keep_their_switch_new_ones_start_off_dropped_ones_leave(
    store: Store, tenant: Context, database_url: str
):
    installed(store, tenant, "1.2", definitions_of("1.2", flows=TWO_FLOWS))
    switched_on(store, tenant, "1.2")
    on(store, tenant, entry_of(database_url, tenant, "shop-flows.orders-sync"))
    on(store, tenant, entry_of(database_url, tenant, "shop-flows.returns-sync"))
    installed(store, tenant, "1.3", definitions_of("1.3", flows=NEW_FLOW))

    switched_on(store, tenant, "1.3")

    assert flows(database_url, tenant) == [
        ("shop-flows.orders-sync", "1.3", True, "on"),
        ("shop-flows.returns-sync", "1.2", False, "on"),
        ("shop-flows.stock-sync", "1.3", True, "off"),
    ]


def test_a_renamed_flow_keeps_its_switch_under_its_new_name(store: Store, tenant: Context, database_url: str):
    installed(store, tenant, "1.2")
    switched_on(store, tenant, "1.2")
    on(store, tenant, entry_of(database_url, tenant, "shop-flows.orders-sync"))
    renamed = [{"name": "shop-flows.order-sync", "renamed_from": "shop-flows.orders-sync"}]
    installed(store, tenant, "1.3", definitions_of("1.3", flows=renamed))

    switched_on(store, tenant, "1.3")

    assert flows(database_url, tenant) == [("shop-flows.order-sync", "1.3", True, "on")]


def test_going_back_moves_the_catalog_back(store: Store, tenant: Context, database_url: str):
    installed(store, tenant, "1.2", definitions_of("1.2", flows=TWO_FLOWS))
    switched_on(store, tenant, "1.2")
    installed(store, tenant, "1.3", definitions_of("1.3", flows=NEW_FLOW))
    switched_on(store, tenant, "1.3")

    switched_on(store, tenant, "1.2")

    assert flows(database_url, tenant) == [
        ("shop-flows.orders-sync", "1.2", True, "off"),
        ("shop-flows.returns-sync", "1.2", True, "off"),
        ("shop-flows.stock-sync", "1.3", False, "off"),
    ]


def test_a_dropped_flows_unstarted_work_is_cancelled_and_its_run_ended(
    store: Store, tenant: Context, database_url: str
):
    installed(store, tenant, "1.2", definitions_of("1.2", flows=TWO_FLOWS))
    switched_on(store, tenant, "1.2")
    returns = entry_of(database_url, tenant, "shop-flows.returns-sync")
    orders = entry_of(database_url, tenant, "shop-flows.orders-sync")
    with store.transaction(tenant) as tx:
        for flow_id, key in ((returns, "r"), (orders, "o")):
            run_id = add_run(tx, NewRun(flow_id=flow_id, started_by="hand", start_key=key))
            add_task(tx, NewTask(kind="plan", flow_id=flow_id, package_version="1.2", run_id=run_id))
    installed(store, tenant, "1.3")

    switched_on(store, tenant, "1.3")

    assert task_states(database_url, tenant) == ["cancelled", "queued"]


def test_a_dropped_flows_run_that_ends_and_wakes_the_next_cancels_that_one_too(
    store: Store, tenant: Context, database_url: str
):
    """Cancelling the running run's last task ends it, which wakes the run waiting behind it: that one is cancelled too."""
    installed(store, tenant, "1.2", definitions_of("1.2", flows=TWO_FLOWS))
    switched_on(store, tenant, "1.2")
    returns = entry_of(database_url, tenant, "shop-flows.returns-sync")
    with store.transaction(tenant) as tx:
        running = add_run(tx, NewRun(flow_id=returns, started_by="hand", start_key="first"))
        add_task(tx, NewTask(kind="plan", flow_id=returns, package_version="1.2", run_id=running))
        behind = add_run(tx, NewRun(flow_id=returns, started_by="hand", start_key="second"))
        waiting = NewTask(
            kind="plan", flow_id=returns, package_version="1.2", run_id=behind, waiting_reason="predecessor"
        )
        add_task(tx, waiting)
    with psycopg.connect(database_url) as connection:  # the first run has started: the engine moves it so
        connection.execute("UPDATE fcon.run SET state = 'running' WHERE id = %s", [running])
    installed(store, tenant, "1.3")

    switched_on(store, tenant, "1.3")

    assert task_states(database_url, tenant) == ["cancelled", "cancelled"]


def test_a_dropped_flows_task_a_worker_claims_meanwhile_is_left_to_run(
    store: Store, tenant: Context, database_url: str, monkeypatch: pytest.MonkeyPatch
):
    """Only unstarted work is cancelled: a task claimed after the switch listed it is not flagged to stop."""
    installed(store, tenant, "1.2", definitions_of("1.2", flows=TWO_FLOWS))
    switched_on(store, tenant, "1.2")
    returns = entry_of(database_url, tenant, "shop-flows.returns-sync")
    with store.transaction(tenant) as tx:
        for key in ("first", "second"):
            run_id = add_run(tx, NewRun(flow_id=returns, started_by="hand", start_key=key))
            add_task(tx, NewTask(kind="plan", flow_id=returns, package_version="1.2", run_id=run_id))
    installed(store, tenant, "1.3")

    def claiming_the_second_first(tx: Transaction, task_id: UUID, row_version: int) -> None:
        """A worker's claim of the other task, as the switch's next statement sees it once committed."""
        tx.execute(
            "UPDATE fcon.task SET state = 'claimed', claim_token = gen_random_uuid(), lease_ends_at = now(),"
            " row_version = row_version + 1 WHERE tenant_id = %(tenant_id)s AND state = 'queued' AND id <> %(id)s",
            {"id": task_id},
        )
        cancel_task(tx, task_id, row_version)

    monkeypatch.setattr(going_live, "cancel_task", claiming_the_second_first)

    switched_on(store, tenant, "1.3")

    with psycopg.connect(database_url) as connection:
        rows = connection.execute(
            "SELECT state, is_cancel_requested FROM fcon.task WHERE tenant_id = %s ORDER BY id", [tenant.tenant_id]
        ).fetchall()
    assert rows == [("cancelled", False), ("claimed", False)]


def test_a_worker_that_lost_the_race_finds_the_switch_done(store: Store, tenant: Context):
    version_id = installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")
    state = state_of(store, tenant)
    assert take_live(store, tenant, state.package_id, version_id)

    assert not take_live(store, tenant, state.package_id, version_id)


def test_a_switch_replaced_meanwhile_is_not_taken_live(store: Store, tenant: Context):
    first = installed(store, tenant, "1.3")
    installed(store, tenant, "1.4")
    switch(store, operator(tenant), "shop-flows", "1.3")
    switch(store, operator(tenant), "shop-flows", "1.4")

    assert not take_live(store, tenant, state_of(store, tenant).package_id, first)
    assert state_of(store, tenant).state == "switching"


def test_a_failed_start_is_counted_with_its_error(store: Store, tenant: Context):
    version_id = installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")
    state = state_of(store, tenant)

    counted = count_failed_start(store, tenant, state.package_id, version_id, "no free host slot")

    assert counted == 1
    after = state_of(store, tenant)
    assert (after.state, after.failed_starts, after.last_error) == ("switching", 1, "no free host slot")


def test_the_tenth_failed_start_fails_the_switch_and_keeps_the_version_on(store: Store, tenant: Context):
    installed(store, tenant, "1.2")
    switched_on(store, tenant, "1.2")
    live = state_of(store, tenant).live_version_id
    version_id = installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")
    state = state_of(store, tenant)
    with store.transaction(tenant) as tx:
        tx.update(PACKAGE_STATE, {"id": state.id}, {"failed_starts": MOST_FAILED_STARTS - 1}, state.row_version)

    count_failed_start(store, tenant, state.package_id, version_id, "it crashed")

    after = state_of(store, tenant)
    assert (after.state, after.failed_starts, after.last_error, after.live_version_id) == (
        "failed",
        10,
        "it crashed",
        live,
    )


def test_a_failed_start_of_a_switch_no_longer_in_progress_is_not_counted(store: Store, tenant: Context):
    version_id = installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")
    state = state_of(store, tenant)
    assert take_live(store, tenant, state.package_id, version_id)

    assert count_failed_start(store, tenant, state.package_id, version_id, "late") is None


def test_a_long_error_is_cut(store: Store, tenant: Context):
    version_id = installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")

    count_failed_start(store, tenant, state_of(store, tenant).package_id, version_id, "x" * 2000)

    assert len(state_of(store, tenant).last_error or "") == 500


def pushed_by_webhook(package: str) -> bytes:
    """A load check's answer for `package` 1.0: one dataset, pushed by a webhook signed with shop-orders' shop_webhook."""
    dataset: dict[str, Any] = {
        "name": f"{package}.orders",
        "key": ["order_id"],
        "source": {"class": "shop.Orders", "described": {}, "settings_schema": None, "connection": "shop-orders"},
        "change": {"kind": "events", "secret": "shop_webhook", "signature": "hmac-sha256"},
    }
    return definitions_of("1.0", package=package, flows=[], datasets=[dataset])


def test_a_switch_whose_webhook_secret_another_package_switched_on_since_fails_with_why(store: Store, tenant: Context):
    installed(store, tenant, "1.0", pushed_by_webhook("shop-flows"))
    version_id = installed(store, tenant, "1.0", pushed_by_webhook("refund-flows"), package="refund-flows")
    switched_on(store, tenant, "1.0")  # shop-flows, installed beside refund-flows while neither was on
    switch(store, operator(tenant), "refund-flows", "1.0")

    assert not take_live(store, tenant, state_of(store, tenant, "refund-flows").package_id, version_id)

    after = state_of(store, tenant, "refund-flows")
    assert (after.state, after.live_version_id, after.target_version_id) == ("failed", None, version_id)
    assert (after.last_error or "").startswith("the switch could not be taken live: refund-flows.orders's webhook")
    assert "shop-flows.orders of shop-flows" in (after.last_error or "")


def pushed_orders(version: str, *, fetches: bool) -> bytes:
    """A load check's answer for shop-flows `version`: its orders pushed as events, their source fetching by key or not."""
    dataset = {
        "name": "shop-flows.orders",
        "change": {"kind": "events"},
        "source": {"implements": ["read", "fetch"] if fetches else ["read"]},
    }
    return definitions_of(version, flows=[], datasets=[dataset])


def test_a_switch_taking_fetch_away_since_a_recording_gave_it_fails_with_why(store: Store, tenant: Context):
    installed(store, tenant, "1.2", pushed_orders("1.2", fetches=False))
    switched_on(store, tenant, "1.2")
    version_id = installed(store, tenant, "1.3", pushed_orders("1.3", fetches=False))
    switch(store, operator(tenant), "shop-flows", "1.3")
    record(store, operator(tenant), read_definitions(json.loads(pushed_orders("1.4", fetches=True))))

    assert not take_live(store, tenant, state_of(store, tenant).package_id, version_id)

    assert state_of(store, tenant).last_error == (
        "the switch could not be taken live: the source of shop-flows.orders can't fetch a record by its key,"
        " as its last version could"
    )


def moved_after_each_read(store: Store, context: Context, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another worker's write on the state row comes right after every read of it, so this one always loses."""
    read = going_live._switching_to  # pyright: ignore[reportPrivateUsage]  # the read the race comes after

    def moved(tx: Transaction, package_id: UUID, version_id: UUID) -> object:
        found = read(tx, package_id, version_id)
        state = state_of(store, context)
        with store.transaction(context) as other:
            other.update(PACKAGE_STATE, {"id": state.id}, {"last_error": "another worker's"}, state.row_version)
        return found

    monkeypatch.setattr(going_live, "_switching_to", moved)


def test_a_switch_whose_row_another_worker_changed_is_left_to_it(
    store: Store, tenant: Context, monkeypatch: pytest.MonkeyPatch
):
    version_id = installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")
    moved_after_each_read(store, tenant, monkeypatch)

    assert not take_live(store, tenant, state_of(store, tenant).package_id, version_id)

    assert state_of(store, tenant).state == "switching"


def test_a_count_that_loses_every_race_is_given_up(store: Store, tenant: Context, monkeypatch: pytest.MonkeyPatch):
    version_id = installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")
    moved_after_each_read(store, tenant, monkeypatch)

    counted = count_failed_start(store, tenant, state_of(store, tenant).package_id, version_id, "it crashed")

    assert (counted, state_of(store, tenant).failed_starts) == (None, 0)


def test_a_flow_only_a_version_never_switched_on_has_stays_out_of_the_code(
    store: Store, tenant: Context, database_url: str
):
    installed(store, tenant, "1.2", definitions_of("1.2", flows=TWO_FLOWS))
    installed(store, tenant, "1.3")

    switched_on(store, tenant, "1.3")

    with psycopg.connect(database_url) as connection:
        rows = connection.execute(
            "SELECT name, is_in_code FROM fcon.catalog_entry WHERE tenant_id = %s ORDER BY name", [tenant.tenant_id]
        ).fetchall()
    assert rows == [("shop-flows.orders-sync", True), ("shop-flows.returns-sync", False)]
