"""Switching a package to an installed version (package-switch, design decisions 1, 5 and 7; spec: package-switch).

`switch` checks the version and writes the package's state row at the row version it read:
switching to the version, which a worker then takes live (`going_live`); `cancel_switch` and
`restart_switch` act on a switch in progress or failed; `list_packages` shows each package. The
registry's rows are written as a publish and an install leave them (`install_kit`, `switch_kit`).
"""

import logging
from collections.abc import Callable

import psycopg
import pytest
from connections_kit import KEY_TEXT
from connections_kit import operator as connections_operator
from install_kit import a_version
from server_kit import DATASET_DEFINITION
from switch_kit import STOCK, WAITING, definitions_of, installed, operator, state_of, switch_on_flow, switched_on

import fcon_sdk as fc
from fcon_sdk.kit import OAuth2
from fcon_server.connections.changing import Target, set_secret, set_setting
from fcon_server.connections.named import named_connections, settable_connections
from fcon_server.connections.refusals import NoSuchConnectionError
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.registry import switching
from fcon_server.registry.going_live import count_failed_start, take_live
from fcon_server.registry.install_refusals import VersionActionRefusedError
from fcon_server.registry.removing import uninstall, withdraw
from fcon_server.registry.switching import (
    PackageShown,
    SwitchRead,
    cancel_switch,
    list_packages,
    read_version_of,
    restart_switch,
    switch,
)
from fcon_server.store.context import Context
from fcon_server.store.errors import ChangedBySomeoneElseError
from fcon_server.store.tables import CONNECTION_SECRET, PACKAGE, PACKAGE_STATE
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Caller, NotAllowedError, Role
from fcon_server.worker.heartbeats import start_worker

pytestmark = pytest.mark.database

KEY = EncryptionKey(KEY_TEXT)
SECRET_SCHEMA = {"properties": {"api_key": {"x-fcon-secret": "api-key"}}, "required": ["api_key"]}


def audited_switches(database_url: str, context: Context) -> list[tuple[object, ...]]:
    with psycopg.connect(database_url) as connection:
        return connection.execute(
            "SELECT created_by, after ->> 'state', after ->> 'target_version_id' FROM fcon.audit"
            " WHERE tenant_id = %s AND table_name = 'fcon.package_state' AND action = 'update' ORDER BY created_at, id",
            [context.tenant_id],
        ).fetchall()


def refused(database_url: str, context: Context) -> list[object]:
    with psycopg.connect(database_url) as connection:
        rows = connection.execute(
            "SELECT reason FROM fcon.audit WHERE tenant_id = %s AND action = 'refused'", [context.tenant_id]
        ).fetchall()
    return [row[0] for row in rows]


def read_of(store: Store, context: Context) -> int:
    """The version of the package's state a page's form sends back."""
    with store.transaction(context) as tx:
        return read_version_of(tx, "shop-flows")


# Asking for a switch.


def test_a_switch_waits_for_a_worker_to_start_the_version(store: Store, tenant: Context, database_url: str):
    installed(store, tenant, "1.2")
    switched_on(store, tenant, "1.2")
    target = installed(store, tenant, "1.3")

    shown = switch(store, operator(tenant), "shop-flows", "1.3")

    assert (shown.live, shown.target, shown.state, shown.waiting_for_worker) == ("1.2", "1.3", "switching", True)
    state = state_of(store, tenant)
    assert (state.state, state.target_version_id, state.failed_starts) == ("switching", target, 0)
    assert state.started_at is not None
    assert audited_switches(database_url, tenant)[-1] == ("user:7", "switching", str(target))


def test_a_live_worker_means_no_wait_for_a_worker(store: Store, tenant: Context):
    installed(store, tenant, "1.3")
    start_worker(store, tenant, "1.0", ())

    assert not switch(store, operator(tenant), "shop-flows", "1.3").waiting_for_worker


def test_a_package_first_switch_has_no_version_on_before_it(store: Store, tenant: Context):
    installed(store, tenant, "1.3")

    shown = switch(store, operator(tenant), "shop-flows", "1.3")

    assert (shown.live, shown.checksum, shown.target) == (None, None, "1.3")


def test_a_new_switch_replaces_one_in_progress(store: Store, tenant: Context):
    installed(store, tenant, "1.3")
    later = installed(store, tenant, "1.4")
    switch(store, operator(tenant), "shop-flows", "1.3")

    switch(store, operator(tenant), "shop-flows", "1.4")

    assert state_of(store, tenant).target_version_id == later


def test_switching_to_the_version_on_says_so_and_cancels_a_switch_in_progress(store: Store, tenant: Context):
    installed(store, tenant, "1.2")
    switched_on(store, tenant, "1.2")
    installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")

    shown = switch(store, operator(tenant), "shop-flows", "1.2")

    assert (shown.already, shown.live, shown.state, shown.target) == (True, "1.2", "none", None)


def test_a_switch_is_logged(store: Store, tenant: Context, caplog: pytest.LogCaptureFixture):
    installed(store, tenant, "1.3")

    with caplog.at_level(logging.INFO, "fcon.registry"):
        switch(store, operator(tenant), "shop-flows", "1.3")

    assert any("switch of shop-flows from none to 1.3" in each.getMessage() for each in caplog.records)


# The checks.


def test_a_version_whose_route_replaces_whole_slices_and_waits_for_a_parent_is_refused(store: Store, tenant: Context):
    parent = {"dataset": "shop-flows.orders", "route": "shop-flows.orders-out", "link_field": "order_id"}
    lines = {"name": "shop-flows.lines-out", "flow": "shop-flows.orders-sync", "dataset": "shop-flows.lines"}
    answer = definitions_of(
        "1.3",
        datasets=[{"name": "shop-flows.lines", **DATASET_DEFINITION}],
        routes=[lines | {"write_mode": "replace_slice", "parent": parent}],
    )
    installed(store, tenant, "1.3", answer)

    with pytest.raises(
        VersionActionRefusedError, match="the route shop-flows.lines-out replaces whole slices"
    ) as refusal:
        switch(store, operator(tenant), "shop-flows", "1.3")

    assert refusal.value.fix.startswith("Publish a new version whose route updates by key, or leaves out the parent")


def test_a_version_not_installed_is_refused(store: Store, tenant: Context, database_url: str):
    a_version(store, tenant, "1.3")

    with pytest.raises(VersionActionRefusedError, match="shop-flows 1.3 is not installed") as refusal:
        switch(store, operator(tenant), "shop-flows", "1.3")

    assert (refusal.value.reason, refusal.value.fix) == ("not-ready", "Install it first: fcon install shop-flows 1.3.")
    assert refused(database_url, tenant) == ["switch refused: shop-flows 1.3 is not installed"]


def test_a_version_not_published_is_not_found(store: Store, tenant: Context):
    with pytest.raises(VersionActionRefusedError, match="shop-flows 1.3 is not published here") as refusal:
        switch(store, operator(tenant), "shop-flows", "1.3")

    assert refusal.value.reason == "not-found"


def test_a_withdrawn_version_is_refused(store: Store, tenant: Context):
    installed(store, tenant, "1.3")
    withdraw(store, operator(tenant), "shop-flows", "1.3")

    with pytest.raises(VersionActionRefusedError, match="shop-flows 1.3 is withdrawn"):
        switch(store, operator(tenant), "shop-flows", "1.3")


def test_going_back_to_a_version_that_never_served_is_refused(store: Store, tenant: Context):
    installed(store, tenant, "1.1")
    installed(store, tenant, "1.3")
    switched_on(store, tenant, "1.3")

    with pytest.raises(VersionActionRefusedError, match="shop-flows 1.1 is older than 1.3 and has never served here"):
        switch(store, operator(tenant), "shop-flows", "1.1")


def test_going_back_to_a_version_that_served_is_allowed(store: Store, tenant: Context):
    installed(store, tenant, "1.2")
    switched_on(store, tenant, "1.2")
    installed(store, tenant, "1.3")
    switched_on(store, tenant, "1.3")

    assert switch(store, operator(tenant), "shop-flows", "1.2").target == "1.2"


def test_a_secret_without_a_value_is_refused_naming_it(store: Store, tenant: Context):
    datasets = [{"name": "shop-flows.orders", "source": {"connection": "shop-api", "settings_schema": SECRET_SCHEMA}}]
    installed(store, tenant, "1.3", definitions_of("1.3", datasets=datasets))

    with pytest.raises(VersionActionRefusedError, match="the connection shop-api has no value for its secret api-key"):
        switch(store, operator(tenant), "shop-flows", "1.3")


def test_a_secret_with_a_value_passes(store: Store, tenant: Context):
    datasets = [{"name": "shop-flows.orders", "source": {"connection": "shop-api", "settings_schema": SECRET_SCHEMA}}]
    installed(store, tenant, "1.3", definitions_of("1.3", datasets=datasets))
    with store.transaction(tenant) as tx:
        tx.insert(CONNECTION_SECRET, {"connection": "shop-api", "secret": "api-key", "sealed": b"x", "key_id": "k"})

    assert switch(store, operator(tenant), "shop-flows", "1.3").target == "1.3"


def test_a_secret_a_new_version_needs_can_be_set_before_its_first_switch(store: Store, tenant: Context):
    """The switch says to set the value: the operator can, though the version's entries aren't in the code yet."""
    datasets = [{"name": "shop-flows.orders", "source": {"connection": "shop-api", "settings_schema": SECRET_SCHEMA}}]
    installed(store, tenant, "1.3", definitions_of("1.3", datasets=datasets))

    set_secret(store, connections_operator(tenant), Target("shop-api", "api-key"), "a-secret-of-the-test", key=KEY)

    assert switch(store, operator(tenant), "shop-flows", "1.3").target == "1.3"


def test_a_setting_a_new_version_needs_can_be_set_before_its_first_switch(store: Store, tenant: Context):
    schema = {"properties": {"base_address": {"type": "string"}}, "required": ["base_address"]}
    datasets = [{"name": "shop-flows.orders", "source": {"connection": "shop-api", "settings_schema": schema}}]
    installed(store, tenant, "1.3", definitions_of("1.3", datasets=datasets))

    set_setting(store, connections_operator(tenant), Target("shop-api", "base_address"), "https://shop.example.test")

    assert switch(store, operator(tenant), "shop-flows", "1.3").target == "1.3"


def test_a_malformed_installed_definition_does_not_stop_other_connections_being_set(store: Store, tenant: Context):
    """An installed version's definitions come from its package's code: one not shaped as expected is passed over."""
    installed(
        store,
        tenant,
        "2.0",
        definitions_of("2.0", package="odd-flows", datasets=[{"name": "odd-flows.x", "source": "x"}]),
        package="odd-flows",
    )
    datasets = [{"name": "shop-flows.orders", "source": {"connection": "shop-api", "settings_schema": SECRET_SCHEMA}}]
    installed(store, tenant, "1.3", definitions_of("1.3", datasets=datasets))

    set_secret(store, connections_operator(tenant), Target("shop-api", "api-key"), "a-secret-of-the-test", key=KEY)

    assert switch(store, operator(tenant), "shop-flows", "1.3").target == "1.3"


class PosConnection(fc.Settings):
    """A side of a POS that signs in by a refresh token."""

    base_url: str = "https://pos.example.test/api"
    token_url: str = "https://pos.example.test/oauth/token"
    client_id: str = "shop-client"
    client_secret: fc.Secret = fc.Secret("client-secret")
    refresh_token: fc.Secret = fc.Secret("refresh-token")


BY_REFRESH_TOKEN = OAuth2(
    grant="refresh_token",
    token_url="token_url",
    client_id="client_id",
    client_secret="client_secret",
    refresh_token="refresh_token",
    base_url="base_url",
)


def test_a_connection_both_on_and_installed_keeps_its_sign_in(store: Store, tenant: Context):
    """The version on is in the code and installed too: an edit to the connection must still find its sign-in."""
    source = {
        "class": "pos.Invoices",
        "described": {},
        "settings_schema": BY_REFRESH_TOKEN.marked(PosConnection.schema()),
        "connection": "shop-pos",
        "side": "read",
        "sign_in": BY_REFRESH_TOKEN.as_json(),
    }
    installed(store, tenant, "1.3", definitions_of("1.3", datasets=[{"name": "shop-flows.invoices", "source": source}]))
    with store.transaction(tenant) as tx:
        for secret in ("read.client-secret", "read.refresh-token"):
            tx.insert(CONNECTION_SECRET, {"connection": "shop-pos", "secret": secret, "sealed": b"x", "key_id": "k"})
    switched_on(store, tenant, "1.3")

    with store.transaction(tenant) as tx:
        in_code, settable = named_connections(tx)["shop-pos"], settable_connections(tx)["shop-pos"]

    assert in_code.sign_in is not None
    assert settable.sign_in == in_code.sign_in


def test_a_withdrawn_versions_connection_cannot_be_set(store: Store, tenant: Context):
    datasets = [{"name": "shop-flows.orders", "source": {"connection": "shop-api", "settings_schema": SECRET_SCHEMA}}]
    installed(store, tenant, "1.3", definitions_of("1.3", datasets=datasets))
    withdraw(store, operator(tenant), "shop-flows", "1.3")

    with pytest.raises(NoSuchConnectionError):
        set_secret(store, connections_operator(tenant), Target("shop-api", "api-key"), "a-secret-of-the-test", key=KEY)


def test_every_failing_check_is_named(store: Store, tenant: Context):
    installed(store, tenant, "1.1")
    installed(store, tenant, "1.3")
    switched_on(store, tenant, "1.3")
    withdraw(store, operator(tenant), "shop-flows", "1.1")

    with pytest.raises(VersionActionRefusedError) as refusal:
        switch(store, operator(tenant), "shop-flows", "1.1")

    assert refusal.value.problem == (
        "shop-flows 1.1 is withdrawn; shop-flows 1.1 is older than 1.3 and has never served here"
    )


def test_a_switch_leaving_its_on_flow_waiting_for_an_off_flow_is_refused(store: Store, tenant: Context):
    installed(store, tenant, "2.0", definitions_of("2.0", package="stock-flows", flows=STOCK), package="stock-flows")
    switched_on(store, tenant, "2.0", package="stock-flows")
    installed(store, tenant, "1.2", definitions_of("1.2", flows=WAITING))
    switched_on(store, tenant, "1.2")
    switch_on_flow(store, tenant, "shop-flows.orders-sync")
    installed(store, tenant, "1.3", definitions_of("1.3", flows=WAITING))

    with pytest.raises(
        VersionActionRefusedError,
        match="shop-flows.orders-sync waits for the data of stock-flows.stock-feed, which is off",
    ):
        switch(store, operator(tenant), "shop-flows", "1.3")


def test_a_switch_dropping_a_flow_another_package_waits_for_is_refused(store: Store, tenant: Context):
    installed(store, tenant, "2.0", definitions_of("2.0", package="stock-flows", flows=STOCK), package="stock-flows")
    switched_on(store, tenant, "2.0", package="stock-flows")
    switch_on_flow(store, tenant, "stock-flows.stock-feed")
    installed(store, tenant, "1.3", definitions_of("1.3", flows=WAITING))
    switched_on(store, tenant, "1.3")
    switch_on_flow(store, tenant, "shop-flows.orders-sync")
    installed(store, tenant, "2.1", definitions_of("2.1", package="stock-flows", flows=[]), package="stock-flows")

    with pytest.raises(VersionActionRefusedError) as refusal:
        switch(store, operator(tenant), "stock-flows", "2.1")

    assert refusal.value.problem == (
        "shop-flows.orders-sync waits for the data of stock-flows.stock-feed, which the new version no longer has"
    )


# Cancelling and restarting.


def test_cancelling_ends_the_switch_and_keeps_the_version_on(store: Store, tenant: Context, database_url: str):
    installed(store, tenant, "1.2")
    switched_on(store, tenant, "1.2")
    installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")

    shown = cancel_switch(store, operator(tenant), "shop-flows")

    assert (shown.live, shown.state, shown.target) == ("1.2", "none", None)
    assert audited_switches(database_url, tenant)[-1] == ("user:7", "none", None)


def test_cancelling_with_no_switch_in_progress_is_refused(store: Store, tenant: Context):
    installed(store, tenant, "1.3")

    with pytest.raises(VersionActionRefusedError, match="shop-flows has no switch in progress"):
        cancel_switch(store, operator(tenant), "shop-flows")


def failed(store: Store, context: Context, error: str = "no free host slot") -> None:
    """The package's switch marked failed after ten starts, as workers mark it."""
    state = state_of(store, context)
    with store.transaction(context) as tx:
        values = {"state": "failed", "failed_starts": 10, "last_error": error}
        tx.update(PACKAGE_STATE, {"id": state.id}, values, state.row_version)


def test_a_failed_switch_is_listed_with_its_last_error(store: Store, tenant: Context):
    installed(store, tenant, "1.2")
    switched_on(store, tenant, "1.2")
    installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")
    failed(store, tenant)

    [shown] = list_packages(store, Caller(tenant, Role.VIEWER))

    assert shown == PackageShown(
        "shop-flows", "1.2", shown.checksum, "1.3", "failed", 10, "no free host slot", live_withdrawn=False
    )


def test_restarting_a_failed_switch_starts_its_count_again(store: Store, tenant: Context):
    installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")
    failed(store, tenant)

    shown = restart_switch(store, operator(tenant), "shop-flows")

    assert (shown.state, shown.failed_starts, shown.last_error) == ("switching", 0, None)


def test_restarting_a_switch_that_has_not_failed_is_refused(store: Store, tenant: Context):
    installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")

    with pytest.raises(VersionActionRefusedError, match="the switch of shop-flows has not failed"):
        restart_switch(store, operator(tenant), "shop-flows")


def test_restarting_checks_the_version_again(store: Store, tenant: Context):
    installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")
    failed(store, tenant)
    withdraw(store, operator(tenant), "shop-flows", "1.3")  # cancels the switch: nothing left to restart

    with pytest.raises(VersionActionRefusedError, match="has not failed"):
        restart_switch(store, operator(tenant), "shop-flows")


# At the version read, as a page's form sends it (packages-flows-workers-pages, decision 2).


def test_a_switch_at_the_version_read_goes_through(store: Store, tenant: Context):
    installed(store, tenant, "1.2")
    installed(store, tenant, "1.3")

    first = switch(store, operator(tenant), "shop-flows", "1.2", read_version=0)
    then = switch(store, operator(tenant), "shop-flows", "1.3", read_version=read_of(store, tenant))

    assert (first.target, then.target) == ("1.2", "1.3")


def test_a_switch_at_a_version_someone_else_moved_is_refused(store: Store, tenant: Context):
    installed(store, tenant, "1.3")
    later = installed(store, tenant, "1.4")
    switch(store, operator(tenant), "shop-flows", "1.4")

    with pytest.raises(ChangedBySomeoneElseError):
        switch(store, operator(tenant), "shop-flows", "1.3", read_version=0)

    assert state_of(store, tenant).target_version_id == later


def test_a_switch_to_the_version_on_its_way_changes_nothing(store: Store, tenant: Context):
    """A second press, its page read before the first; the starts that failed stay counted."""
    installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")
    state = state_of(store, tenant)
    with store.transaction(tenant) as tx:
        tx.update(PACKAGE_STATE, {"id": state.id}, {"failed_starts": 3, "last_error": "no slot"}, state.row_version)

    shown = switch(store, operator(tenant), "shop-flows", "1.3", read_version=0)

    assert (shown.state, shown.target, shown.failed_starts) == ("switching", "1.3", 3)
    assert state_of(store, tenant).row_version == state.row_version + 1  # the count's own write only


def test_a_cancel_pressed_twice_cancels_once(store: Store, tenant: Context):
    installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")
    seen = SwitchRead(read_of(store, tenant), "1.3")
    cancel_switch(store, operator(tenant), "shop-flows", read=seen)

    shown = cancel_switch(store, operator(tenant), "shop-flows", read=seen)

    assert shown.state == "none"
    assert state_of(store, tenant).row_version == seen.read_version + 1


def test_a_cancel_of_a_switch_that_took_effect_meanwhile_is_refused(store: Store, tenant: Context):
    installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")
    seen = SwitchRead(read_of(store, tenant), "1.3")
    state = state_of(store, tenant)
    assert state.target_version_id is not None and take_live(store, tenant, state.package_id, state.target_version_id)

    with pytest.raises(ChangedBySomeoneElseError):
        cancel_switch(store, operator(tenant), "shop-flows", read=seen)


def test_a_start_that_failed_since_it_was_read_refuses_no_cancel(store: Store, tenant: Context):
    """A worker's count is no one's change: the switch is still the one the page showed."""
    target = installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")
    seen = SwitchRead(read_of(store, tenant), "1.3")
    for _ in range(2):
        count_failed_start(store, tenant, state_of(store, tenant).package_id, target, "no free host slot")

    assert cancel_switch(store, operator(tenant), "shop-flows", read=seen).state == "none"


def test_a_switch_someone_else_made_after_a_failed_start_refuses_one_read_before(store: Store, tenant: Context):
    target = installed(store, tenant, "1.3")
    installed(store, tenant, "1.4")
    switch(store, operator(tenant), "shop-flows", "1.3")
    read = read_of(store, tenant)
    count_failed_start(store, tenant, state_of(store, tenant).package_id, target, "no free host slot")
    cancel_switch(store, operator(tenant), "shop-flows")

    with pytest.raises(ChangedBySomeoneElseError):
        switch(store, operator(tenant), "shop-flows", "1.4", read_version=read)


def test_a_cancel_of_a_switch_someone_else_changed_is_refused(store: Store, tenant: Context):
    installed(store, tenant, "1.3")
    installed(store, tenant, "1.4")
    switch(store, operator(tenant), "shop-flows", "1.3")
    read = read_of(store, tenant)
    switch(store, operator(tenant), "shop-flows", "1.4")

    with pytest.raises(ChangedBySomeoneElseError):
        cancel_switch(store, operator(tenant), "shop-flows", read=SwitchRead(read, "1.3"))

    assert state_of(store, tenant).state == "switching"


def test_a_failed_switch_asked_for_again_starts_its_count_again(store: Store, tenant: Context):
    """What Try again on a package's page asks for."""
    installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")
    failed(store, tenant)

    shown = switch(store, operator(tenant), "shop-flows", "1.3", read_version=read_of(store, tenant))

    assert (shown.state, shown.failed_starts, shown.last_error) == ("switching", 0, None)


def test_a_failed_switch_that_failed_again_since_it_was_read_is_not_started(store: Store, tenant: Context):
    installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")
    failed(store, tenant)
    read = read_of(store, tenant)
    restart_switch(store, operator(tenant), "shop-flows")
    failed(store, tenant, "its code crashed")

    with pytest.raises(ChangedBySomeoneElseError):
        switch(store, operator(tenant), "shop-flows", "1.3", read_version=read)

    assert state_of(store, tenant).last_error == "its code crashed"


# Withdrawing and uninstalling.


def test_withdrawing_the_target_cancels_the_switch(store: Store, tenant: Context):
    installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")

    withdraw(store, operator(tenant), "shop-flows", "1.3")

    assert (state_of(store, tenant).state, state_of(store, tenant).target_version_id) == ("none", None)


def test_uninstalling_the_target_cancels_the_switch(store: Store, tenant: Context):
    installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")

    uninstall(store, operator(tenant), "shop-flows", "1.3")

    assert state_of(store, tenant).state == "none"


def test_uninstalling_the_version_on_is_refused(store: Store, tenant: Context):
    installed(store, tenant, "1.3")
    switched_on(store, tenant, "1.3")

    with pytest.raises(VersionActionRefusedError, match="shop-flows 1.3 is switched on") as refusal:
        uninstall(store, operator(tenant), "shop-flows", "1.3")

    assert refusal.value.reason == "switched-on"


def test_withdrawing_the_version_on_keeps_it_on_and_flags_it(store: Store, tenant: Context):
    installed(store, tenant, "1.3")
    switched_on(store, tenant, "1.3")

    removed = withdraw(store, operator(tenant), "shop-flows", "1.3")

    assert removed.switched_on
    [shown] = list_packages(store, Caller(tenant, Role.VIEWER))
    assert (shown.live, shown.live_withdrawn) == ("1.3", True)


# Who may, and the listing.


def test_a_viewer_may_not_switch(store: Store, tenant: Context):
    with pytest.raises(NotAllowedError):
        switch(store, Caller(tenant, Role.VIEWER), "shop-flows", "1.3")


def test_a_viewer_may_not_cancel_or_restart(store: Store, tenant: Context):
    with pytest.raises(NotAllowedError):
        cancel_switch(store, Caller(tenant, Role.VIEWER), "shop-flows")
    with pytest.raises(NotAllowedError):
        restart_switch(store, Caller(tenant, Role.VIEWER), "shop-flows")


def test_the_listing_shows_every_package_by_name(store: Store, tenant: Context):
    installed(store, tenant, "1.3")
    installed(store, tenant, "2.0", package="stock-flows")
    switched_on(store, tenant, "2.0", package="stock-flows")

    listed = list_packages(store, Caller(tenant, Role.VIEWER))

    assert [(each.package, each.live, each.state) for each in listed] == [
        ("shop-flows", None, "none"),
        ("stock-flows", "2.0", "none"),
    ]


def test_another_tenants_packages_are_not_listed(store: Store, tenant: Context, new_tenant: Callable[[], Context]):
    installed(store, tenant, "1.3")

    assert list_packages(store, Caller(new_tenant(), Role.VIEWER)) == []


def test_a_package_with_no_version_published_is_not_listed(store: Store, tenant: Context):
    with store.transaction(tenant) as tx:
        tx.insert(PACKAGE, {"name": "shop-flows"})

    assert list_packages(store, Caller(tenant, Role.VIEWER)) == []


def test_a_package_never_published_has_no_switch_to_cancel(store: Store, tenant: Context):
    with pytest.raises(VersionActionRefusedError, match="shop-flows is not published here"):
        cancel_switch(store, operator(tenant), "shop-flows")


def test_switching_to_the_version_on_with_no_switch_in_progress_changes_nothing(store: Store, tenant: Context):
    installed(store, tenant, "1.2")
    switched_on(store, tenant, "1.2")

    shown = switch(store, operator(tenant), "shop-flows", "1.2")

    assert (shown.already, shown.live, shown.target) == (True, "1.2", None)


def test_a_restart_that_another_person_made_first_is_refused(
    store: Store, tenant: Context, monkeypatch: pytest.MonkeyPatch
):
    """The switch was failed when it was read, and is starting again by the time its row is locked."""
    installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")
    failed(store, tenant)
    lock = switching._locked_version  # pyright: ignore[reportPrivateUsage]  # the step the race comes before

    def restarted_first(tx: Transaction, package: str, version: str) -> object:
        state = state_of(store, tenant)
        with store.transaction(tenant) as other:
            other.update(PACKAGE_STATE, {"id": state.id}, {"state": "switching"}, state.row_version)
        return lock(tx, package, version)

    monkeypatch.setattr(switching, "_locked_version", restarted_first)

    with pytest.raises(VersionActionRefusedError, match="has not failed"):
        restart_switch(store, operator(tenant), "shop-flows")
