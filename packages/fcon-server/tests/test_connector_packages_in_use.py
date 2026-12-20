"""Reading the connector packages in use (connector-packages, design decisions 6 and 8).

The connector packages the latest recorded version of each flow package uses, each with what it can
do as its definitions file describes it, the flow packages that use it, the connections its
streams and operations reach, and the flows that use them. A package no longer used by the code
now is not in use; another tenant's are never read.
"""

from collections.abc import Callable

import pytest
from connector_packages_kit import TILL, TILL_ITEM, bound, shop

from fcon_server.catalog.connector_packages import (
    NoSuchConnectorPackageError,
    UsedBy,
    in_use,
    package_in_use,
)
from fcon_server.catalog.definitions import read_definitions
from fcon_server.catalog.recording import record
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role

pytestmark = pytest.mark.database


def developer(context: Context) -> Caller:
    return Caller(context, Role.DEVELOPER)


def viewer(context: Context) -> Caller:
    return Caller(context, Role.VIEWER)


def test_a_package_in_use_is_read_with_what_it_can_do(store: Store, tenant: Context):
    record(store, developer(tenant), shop())

    [till] = in_use(store, viewer(tenant))

    assert (till.name, till.version, till.display_name) == (TILL, "1.2", "Connector for Till")
    capabilities = till.capabilities
    assert (capabilities.read_modes, capabilities.repeat_safe, capabilities.deletes) == (
        ("cursor",),
        "update_by_key",
        "apply",
    )
    assert (capabilities.calls_per_minute, capabilities.calls_per_day) == (100, None)


def test_its_streams_and_operations_come_with_their_keys(store: Store, tenant: Context):
    record(store, developer(tenant), shop())

    [till] = in_use(store, viewer(tenant))

    [invoices] = till.streams
    assert (invoices.name, invoices.key, invoices.change, invoices.change_field, invoices.overridable) == (
        "invoices",
        "invoice_id",
        "cursor",
        "updated_at",
        ("lookback",),
    )
    assert [(each.name, each.key, each.repeat_safe, each.deletes, each.overridable) for each in till.operations] == [
        ("prices", "sku", "update_by_key", "apply", ("price_list",)),
        ("stock", "sku", None, "skip", ()),
    ]


def test_a_general_stream_or_operation_comes_marked_general(store: Store, tenant: Context):
    table = {"name": "table", "key": None, "change": None, "shape": None, "overridable": ["table", "key"]}
    upsert = {"name": "upsert", "key": None, "shape": None, "repeat_safe": "update_by_key", "deletes": "apply"}
    general = {"general": True, "needs": ["table", "key"]}
    till = TILL_ITEM | {"streams": [table | general], "operations": [upsert | general, *TILL_ITEM["operations"]]}
    record(store, developer(tenant), shop(till=till))

    [package] = in_use(store, viewer(tenant))

    assert [(each.name, each.general) for each in (*package.streams, *package.operations)] == [
        ("table", True),
        ("upsert", True),
        ("prices", False),
        ("stock", False),
    ]


def test_it_comes_with_what_uses_it(store: Store, tenant: Context):
    record(store, developer(tenant), shop())

    [till] = in_use(store, viewer(tenant))

    assert till.used_by == (UsedBy("shop-flows", "1.0"),)
    assert (till.connections, till.flows) == (("shop-till",), ("shop-flows.prices-out",))


def test_a_bound_connector_naming_no_connection_adds_none(store: Store, tenant: Context):
    unnamed = bound(TILL, "1.2", "stream", "invoices", connection=None)
    definitions = {
        "package": "shop-flows",
        "version": "1.0",
        "datasets": [{"name": "shop-flows.invoices", "source": unnamed}],
        "connector_packages": [TILL_ITEM],
    }
    record(store, developer(tenant), read_definitions(definitions))

    [till] = in_use(store, viewer(tenant))

    assert (till.connections, till.flows) == ((), ())


def test_none_is_in_use_before_any_code_uses_one(store: Store, tenant: Context):
    record(store, developer(tenant), shop(till=None))

    assert in_use(store, viewer(tenant)) == []


def test_a_package_the_latest_version_no_longer_uses_is_not_in_use(store: Store, tenant: Context):
    record(store, developer(tenant), shop("1.0"))
    record(store, developer(tenant), shop("1.1", till=None))

    assert in_use(store, viewer(tenant)) == []


def test_the_latest_version_s_package_version_is_the_one_in_use(store: Store, tenant: Context):
    record(store, developer(tenant), shop("1.0"))
    record(store, developer(tenant), shop("1.1", till={**TILL_ITEM, "version": "1.3"}))

    assert [(each.version, each.used_by) for each in in_use(store, viewer(tenant))] == [
        ("1.3", (UsedBy("shop-flows", "1.1"),))
    ]


def test_two_flow_packages_using_one_package_version_share_its_line(store: Store, tenant: Context):
    record(store, developer(tenant), shop(package="shop-flows"))
    record(store, developer(tenant), shop(package="back-office"))

    [till] = in_use(store, viewer(tenant))

    assert till.used_by == (UsedBy("back-office", "1.0"), UsedBy("shop-flows", "1.0"))
    assert till.flows == ("back-office.prices-out", "shop-flows.prices-out")


def test_two_versions_in_use_are_two_lines(store: Store, tenant: Context):
    record(store, developer(tenant), shop(package="shop-flows"))
    record(store, developer(tenant), shop(package="back-office", till={**TILL_ITEM, "version": "1.3"}))

    assert [(each.version, each.used_by) for each in in_use(store, viewer(tenant))] == [
        ("1.2", (UsedBy("shop-flows", "1.0"),)),
        ("1.3", (UsedBy("back-office", "1.0"),)),
    ]


def test_one_package_in_use_is_read_by_its_name_and_version(store: Store, tenant: Context):
    record(store, developer(tenant), shop())

    till = package_in_use(store, viewer(tenant), TILL, "1.2")

    assert (till.display_name, till.used_by) == ("Connector for Till", (UsedBy("shop-flows", "1.0"),))


@pytest.mark.parametrize(("name", "version"), [("fcon-connector-other", "1.2"), (TILL, "1.3")])
def test_a_package_not_in_use_is_not_found(store: Store, tenant: Context, name: str, version: str):
    record(store, developer(tenant), shop())

    with pytest.raises(NoSuchConnectorPackageError):
        package_in_use(store, viewer(tenant), name, version)


def test_another_tenant_s_packages_in_use_are_never_read(
    store: Store, tenant: Context, new_tenant: Callable[[], Context]
):
    other = new_tenant()
    record(store, developer(other), shop())

    assert in_use(store, viewer(tenant)) == []
    with pytest.raises(NoSuchConnectorPackageError):
        package_in_use(store, viewer(tenant), TILL, "1.2")


def test_another_tenant_s_flows_never_show_as_using_a_package(
    store: Store, tenant: Context, new_tenant: Callable[[], Context]
):
    record(store, developer(tenant), shop())
    record(store, developer(new_tenant()), shop(package="back-office"))

    [till] = in_use(store, viewer(tenant))

    assert (till.used_by, till.flows) == ((UsedBy("shop-flows", "1.0"),), ("shop-flows.prices-out",))


def test_a_description_missing_its_parts_reads_as_offering_nothing(store: Store, tenant: Context):
    bare = {"name": TILL, "version": "1.2"}
    record(store, developer(tenant), shop(till=bare))

    [till] = in_use(store, viewer(tenant))

    assert (till.display_name, till.streams, till.operations) == (TILL, (), ())
    assert till.capabilities.read_modes == ()
    assert (till.capabilities.calls_per_minute, till.capabilities.repeat_safe) == (None, None)
