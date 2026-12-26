"""Seeing connections (connection-secrets decisions 1, 2, 5 and 8; spec: connections).

The list shows every connection the code names, what uses it, how many of its settings and
secrets have a value, and its last test; one connection shows each setting's value in force with
its source and version, and each secret only as set or not.
"""

from collections.abc import Callable

import pytest
from connections_kit import (
    API_KEY,
    AT,
    CODE_BASE_ADDRESS,
    ERP,
    ERP_ORDERS,
    KEY_TEXT,
    PRICES,
    PRICES_TO_ERP,
    SECRET_VALUE,
    TILL,
    operator,
    recorder,
    shop,
    till_shop,
    viewer,
)
from switch_kit import definitions_of, installed, switched_on

from fcon_sdk.boundary.self_check import CheckLine
from fcon_server.catalog.recording import record
from fcon_server.connections.changing import Target, clear_setting, record_test, set_secret, set_setting
from fcon_server.connections.refusals import NoSuchConnectionError
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.connections.shown_values import ShownSecret, ShownSetting, Source
from fcon_server.connections.viewing import LastTest, ShownConnection, list_connections, show_connection
from fcon_server.store.clock import FixedClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import ConnectionSource, Store
from fcon_server.users.rights import NotAllowedError

pytestmark = pytest.mark.database

KEY = EncryptionKey(KEY_TEXT)


@pytest.fixture
def clocked(store_source: ConnectionSource) -> Store:
    """The store on the session's database, its clock fixed at AT."""
    return Store(store_source, FixedClock(AT), new_id)


@pytest.fixture
def recorded(clocked: Store, tenant: Context) -> Context:
    """A tenant where shop-flows 1.0 has been recorded."""
    record(clocked, recorder(tenant), shop())
    return tenant


def setting(shown: ShownConnection, name: str) -> ShownSetting:
    return next(each for each in shown.settings if each.setting == name)


def test_a_connection_only_an_installed_version_names_is_shown_to_set_before_the_switch(
    clocked: Store, recorded: Context
):
    """Its switch refuses a connection without its values, so its page is there first."""
    source = {
        "class": "shop.Till",
        "described": {},
        "settings_schema": {"properties": {"api_key": {"x-fcon-secret": "api-key"}}},
        "connection": "till-new",
    }
    datasets = [{"name": "till-flows.sales", "key": ["id"], "source": source}]
    definitions = definitions_of("2.0", package="till-flows", datasets=datasets)
    installed(clocked, recorded, "2.0", definitions, package="till-flows")

    malformed = source | {"settings_schema": {"properties": {"base": "text"}}, "connection": "till-odd"}
    odd = definitions_of(
        "1.0", package="odd-flows", datasets=[{"name": "odd-flows.a", "key": ["id"], "source": malformed}]
    )
    installed(clocked, recorded, "1.0", odd, package="odd-flows")

    before = show_connection(clocked, operator(recorded), "till-new")
    set_secret(clocked, operator(recorded), Target("till-new", "api-key"), SECRET_VALUE, key=KEY)
    listed = {each.name: each for each in list_connections(clocked, operator(recorded))}

    assert (before.used_by, before.is_in_code) == ("till-flows.sales, not switched on yet", False)
    assert [(each.secret, each.is_set) for each in before.secrets] == [("api-key", False)]
    assert (listed["till-new"].used_by, listed["till-new"].secrets_count[0]) == (before.used_by, 1)
    with pytest.raises(NoSuchConnectionError):  # a package's own malformed answer stops no other's page
        show_connection(clocked, operator(recorded), "till-odd")


def test_the_list_shows_a_connection_to_come_before_it_has_a_value_naming_each_user_once(
    clocked: Store, recorded: Context
):
    """The verifier, #173: the operator finds it in the list before the switch, as two installed versions name it."""
    source = {
        "class": "shop.Till",
        "described": {},
        "settings_schema": {"properties": {"api_key": {"x-fcon-secret": "api-key"}}},
        "connection": "till-new",
    }
    datasets = [{"name": "till-flows.sales", "key": ["id"], "source": source}]
    for version in ("2.0", "2.1"):
        installed(
            clocked,
            recorded,
            version,
            definitions_of(version, package="till-flows", datasets=datasets),
            package="till-flows",
        )

    listed = {each.name: each for each in list_connections(clocked, operator(recorded))}

    assert (listed["till-new"].used_by, listed["till-new"].secrets_count[0]) == (
        "till-flows.sales, not switched on yet",
        0,
    )


def test_a_connection_a_later_version_dropped_is_no_longer_in_the_code(clocked: Store, tenant: Context):
    """The version that named it is still installed, and served before: it is not one to come."""
    source = {
        "class": "shop.Till",
        "described": {},
        "settings_schema": {"properties": {"base": {"type": "string"}}},
        "connection": "till-old",
    }
    datasets = [{"name": "till-flows.sales", "key": ["id"], "source": source}]
    old = definitions_of("1.0", package="till-flows", datasets=datasets)
    installed(clocked, tenant, "1.0", old, package="till-flows")
    switched_on(clocked, tenant, "1.0", package="till-flows")
    installed(clocked, tenant, "1.1", package="till-flows")
    switched_on(clocked, tenant, "1.1", package="till-flows")

    shown = show_connection(clocked, operator(tenant), "till-old")

    assert (shown.used_by, [each.setting for each in shown.settings]) == ("no longer in the code", ["base"])


# -- the list ---------------------------------------------------------------


def test_the_list_has_every_connection_the_code_names_in_name_order(clocked: Store, recorded: Context):
    assert [each.name for each in list_connections(clocked, operator(recorded))] == [ERP_ORDERS, ERP]


def test_the_list_says_what_uses_a_connection(clocked: Store, recorded: Context):
    listed = list_connections(clocked, operator(recorded))

    assert [each.users for each in listed] == [(PRICES_TO_ERP,), (PRICES,)]


def test_the_list_counts_the_settings_with_a_value_in_force(clocked: Store, recorded: Context):
    erp = list_connections(clocked, operator(recorded))[1]

    assert (erp.settings_count[0], len(erp.settings)) == (2, 3)


def test_the_list_counts_the_secrets_set(clocked: Store, recorded: Context):
    set_secret(clocked, operator(recorded), Target(ERP, API_KEY), SECRET_VALUE, key=KEY)

    erp = list_connections(clocked, operator(recorded))[1]

    assert (erp.secrets_count[0], len(erp.secrets)) == (1, 1)


def test_the_list_says_no_test_yet(clocked: Store, recorded: Context):
    assert list_connections(clocked, operator(recorded))[1].last_test is None


def test_the_list_shows_the_last_test(clocked: Store, recorded: Context):
    record_test(clocked, operator(recorded), ERP, None)

    last = list_connections(clocked, operator(recorded))[1].last_test

    assert last is not None
    assert (last.is_ok, last.reason, last.tested_by, last.tested_at) == (True, None, "system:test", AT)


def test_a_connection_no_longer_in_the_code_with_values_is_listed_flagged(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded), Target(ERP, "client_id"), "trial-client")
    record(clocked, recorder(recorded), shop("1.1", source=None))

    listed = {each.name: each for each in list_connections(clocked, operator(recorded))}

    assert (listed[ERP].is_in_code, listed[ERP].users) == (False, ())


def test_a_connection_no_longer_in_the_code_without_values_is_not_listed(clocked: Store, recorded: Context):
    record(clocked, recorder(recorded), shop("1.1", source=None))

    assert [each.name for each in list_connections(clocked, operator(recorded))] == [ERP_ORDERS]


def test_another_tenants_connections_are_not_listed(
    clocked: Store, recorded: Context, new_tenant: Callable[[], Context]
):
    other = new_tenant()

    assert list_connections(clocked, operator(other)) == []


def test_a_viewer_may_not_see_the_list(clocked: Store, recorded: Context):
    with pytest.raises(NotAllowedError):
        list_connections(clocked, viewer(recorded))


# -- one connection ---------------------------------------------------------------


def test_the_codes_value_is_in_force_without_an_operators(clocked: Store, recorded: Context):
    shown = show_connection(clocked, operator(recorded), ERP)

    assert setting(shown, "base_address") == ShownSetting(
        "base_address", CODE_BASE_ADDRESS, Source.CODE, None, None, 0, has_default=True
    )


def test_a_setting_neither_gives_is_not_set(clocked: Store, recorded: Context):
    shown = show_connection(clocked, operator(recorded), ERP)

    assert setting(shown, "client_id") == ShownSetting("client_id", None, Source.NOT_SET, None, None, 0)


def test_a_code_value_of_a_whole_number_is_shown_as_text(clocked: Store, recorded: Context):
    assert setting(show_connection(clocked, operator(recorded), ERP), "batch_size").value == "500"


def test_the_operators_value_is_in_force_with_who_set_it_when_and_its_version(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded), Target(ERP, "base_address"), "https://erp-test.example.test/api")

    shown = show_connection(clocked, operator(recorded), ERP)

    assert setting(shown, "base_address") == ShownSetting(
        "base_address", "https://erp-test.example.test/api", Source.OPERATOR, "system:test", AT, 1, has_default=True
    )


def test_clearing_the_operators_value_brings_back_the_codes_at_the_next_version(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded), Target(ERP, "base_address"), "https://erp-test.example.test/api")
    clear_setting(clocked, operator(recorded), Target(ERP, "base_address"))

    shown = show_connection(clocked, operator(recorded), ERP)

    assert setting(shown, "base_address") == ShownSetting(
        "base_address", CODE_BASE_ADDRESS, Source.CODE, None, None, 2, has_default=True
    )


def test_the_settings_are_shown_in_name_order(clocked: Store, recorded: Context):
    shown = show_connection(clocked, operator(recorded), ERP)

    assert [each.setting for each in shown.settings] == ["base_address", "batch_size", "client_id"]


def test_a_secret_not_set_is_shown_so(clocked: Store, recorded: Context):
    shown = show_connection(clocked, operator(recorded), ERP)

    assert shown.secrets == (ShownSecret(API_KEY, False, None, None, 0),)


def test_a_secret_set_is_shown_with_who_set_it_and_when_never_its_value(clocked: Store, recorded: Context):
    set_secret(clocked, operator(recorded), Target(ERP, API_KEY), SECRET_VALUE, key=KEY)

    shown = show_connection(clocked, operator(recorded), ERP)

    assert shown.secrets == (ShownSecret(API_KEY, True, "system:test", AT, 1),)
    assert SECRET_VALUE not in repr(shown)


def test_the_connection_shows_what_uses_it(clocked: Store, recorded: Context):
    assert show_connection(clocked, operator(recorded), ERP).users == (PRICES,)


def test_the_last_of_several_tests_is_shown(clocked: Store, recorded: Context, store_source: ConnectionSource):
    record_test(clocked, operator(recorded), ERP, None)
    later = Store(store_source, FixedClock(AT.replace(minute=5)), new_id)
    record_test(later, operator(recorded), ERP, "the ERP refused the key")

    shown = show_connection(clocked, operator(recorded), ERP)

    assert shown.last_test == LastTest(False, "the ERP refused the key", "system:test", AT.replace(minute=5))


def test_a_connection_no_longer_in_the_code_shows_its_stored_values(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded), Target(ERP, "client_id"), "trial-client")
    set_secret(clocked, operator(recorded), Target(ERP, API_KEY), SECRET_VALUE, key=KEY)
    record(clocked, recorder(recorded), shop("1.1", source=None))

    shown = show_connection(clocked, operator(recorded), ERP)

    assert (shown.is_in_code, shown.settings, [each.secret for each in shown.secrets]) == (
        False,
        (ShownSetting("client_id", "trial-client", Source.OPERATOR, "system:test", AT, 1),),
        [API_KEY],
    )


def test_an_unknown_connection_is_refused(clocked: Store, recorded: Context):
    with pytest.raises(NoSuchConnectionError, match="erp-nope"):
        show_connection(clocked, operator(recorded), "erp-nope")


def test_a_viewer_may_not_see_a_connection(clocked: Store, recorded: Context):
    with pytest.raises(NotAllowedError):
        show_connection(clocked, viewer(recorded), ERP)


# -- a connector package's connection: its two sides ----------------------------------


@pytest.fixture
def till(clocked: Store, tenant: Context) -> Context:
    """A tenant where shop-flows reads and writes through the till package's connection."""
    record(clocked, recorder(tenant), till_shop())
    return tenant


def test_setting_the_write_sides_secret_leaves_the_read_sides_not_set(clocked: Store, till: Context):
    set_secret(clocked, operator(till), Target(TILL, f"write.{API_KEY}"), SECRET_VALUE, key=KEY)

    shown = show_connection(clocked, operator(till), TILL)

    assert {each.secret: each.is_set for each in shown.secrets} == {f"read.{API_KEY}": False, f"write.{API_KEY}": True}


def test_the_list_counts_the_secrets_of_both_sides_together(clocked: Store, till: Context):
    set_secret(clocked, operator(till), Target(TILL, f"write.{API_KEY}"), SECRET_VALUE, key=KEY)

    (listed,) = list_connections(clocked, operator(till))

    assert (listed.secrets_count[0], len(listed.secrets)) == (1, 2)


def test_another_tenants_test_lines_are_never_read(clocked: Store, till: Context, new_tenant: Callable[[], Context]):
    record_test(clocked, operator(till), TILL, None, (CheckLine("side", "read", "ok"),))
    other = new_tenant()
    record(clocked, recorder(other), till_shop())

    assert show_connection(clocked, operator(other), TILL).last_test is None


def test_a_tests_lines_are_shown_with_it(clocked: Store, till: Context):
    record_test(clocked, operator(till), TILL, "read side: refused", (CheckLine("side", "read", "failed", "refused"),))

    last = show_connection(clocked, operator(till), TILL).last_test

    assert last is not None and last.lines == (CheckLine("side", "read", "failed", "refused"),)
