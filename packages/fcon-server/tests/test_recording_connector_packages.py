"""Recording the connector packages a package version uses (connector-packages, design decision 6).

Each connector package a definitions file lists is stored with its package version, in the
recording's transaction and the recording's tenant, rows only added.
"""

from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from fcon_server.catalog.definitions import PackageDefinitions, read_definitions
from fcon_server.catalog.recording import record
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role

pytestmark = pytest.mark.database

TILL = {
    "name": "fcon-connector-till",
    "version": "1.2",
    "display_name": "Connector for Till",
    "capabilities": {"read_modes": ["cursor"], "calls_per_minute": 100},
    "streams": [{"name": "invoices", "key": "invoice_id"}],
    "operations": [{"name": "prices", "key": "sku"}],
}


def shop(version: str = "1.0", **top: Any) -> PackageDefinitions:
    return read_definitions({"package": "shop-flows", "version": version, "datasets": [], **top})


def used(database_url: str, context: Context) -> list[tuple[object, ...]]:
    """The connector packages stored in the tenant: the package version they are of, their name, version, description."""
    with psycopg.connect(database_url) as connection:
        return connection.execute(
            "SELECT v.package, v.version, u.name, u.version, u.description FROM fcon.connector_package_use u"
            " JOIN fcon.package_version v ON v.tenant_id = u.tenant_id AND v.id = u.package_version_id"
            " WHERE u.tenant_id = %s ORDER BY v.version, u.name",
            (context.tenant_id,),
        ).fetchall()


def developer(context: Context) -> Caller:
    return Caller(context, Role.DEVELOPER)


def test_each_connector_package_used_is_stored_with_its_package_version(
    store: Store, tenant: Context, database_url: str
):
    record(store, developer(tenant), shop(connector_packages=[TILL]))

    assert used(database_url, tenant) == [("shop-flows", "1.0", "fcon-connector-till", "1.2", TILL)]


def test_a_package_version_that_uses_no_connector_package_stores_none(store: Store, tenant: Context, database_url: str):
    record(store, developer(tenant), shop())

    assert used(database_url, tenant) == []


def test_recording_a_version_again_stores_its_packages_once(store: Store, tenant: Context, database_url: str):
    record(store, developer(tenant), shop(connector_packages=[TILL]))

    record(store, developer(tenant), shop(connector_packages=[TILL]))

    assert len(used(database_url, tenant)) == 1


def test_each_version_keeps_the_package_version_it_used(store: Store, tenant: Context, database_url: str):
    record(store, developer(tenant), shop("1.0", connector_packages=[TILL]))

    record(store, developer(tenant), shop("1.1", connector_packages=[{**TILL, "version": "1.3"}]))

    assert [(row[1], row[3]) for row in used(database_url, tenant)] == [("1.0", "1.2"), ("1.1", "1.3")]


def test_another_tenants_recording_stores_its_own_rows(
    store: Store, tenant: Context, new_tenant: Callable[[], Context], database_url: str
):
    record(store, developer(tenant), shop(connector_packages=[TILL]))
    other = new_tenant()

    record(store, developer(other), shop(connector_packages=[{**TILL, "version": "1.3"}]))

    assert [row[3] for row in used(database_url, tenant)] == ["1.2"]
