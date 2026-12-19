"""The sweeper's removal of registry uploads left incomplete (package-registry, design decision 8).

A version and a stored file left incomplete for more than a day, by the database's clock, are
removed, each in a transaction of its own in its tenant, and logged under `fcon.registry`; a
version's file goes with it unless another row names it. The scans see every tenant's rows, so
each test looks only at its own tenant's.
"""

import logging
from collections.abc import Callable
from pathlib import Path

import psycopg
import pytest
from registry_kit import FailingBody, a_package_file

from fcon_server.engine.sweeper import remove_incomplete_uploads
from fcon_server.registry.indexes import Fetching, index_opener
from fcon_server.registry.publishing import Registry, Upload, publish
from fcon_server.registry.storage import PostgresStorage
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role

pytestmark = pytest.mark.database


def a_cut_off_upload(store: Store, context: Context, folder: Path, version: str = "1.3") -> str:
    """Starts a publish of shop-flows `version` whose body never arrives; gives its checksum."""
    file = a_package_file(folder, version=version)
    registry = Registry(store, "staging", None, Fetching(index_opener(proxies={})))
    with pytest.raises(ConnectionResetError):
        publish(
            registry,
            Caller(context, Role.OPERATOR),
            Upload("shop-flows", version, file.checksum, file.length, FailingBody(ConnectionResetError("gone"))),
        )
    return file.checksum


def aged(database_url: str, context: Context, table: str, hours: int = 25) -> None:
    """Moves every row of the tenant's `table` back by `hours`, as if it had waited that long."""
    with psycopg.connect(database_url) as connection:
        connection.execute(
            f"UPDATE fcon.{table} SET updated_at = updated_at - make_interval(hours => %s) WHERE tenant_id = %s",  # noqa: S608 - the test's own table names
            [hours, context.tenant_id],
        )


def rows(database_url: str, query: str, context: Context) -> list[tuple[object, ...]]:
    with psycopg.connect(database_url) as connection:
        return connection.execute(query.encode(), [context.tenant_id]).fetchall()


def held(database_url: str, context: Context) -> tuple[list[tuple[object, ...]], list[tuple[object, ...]]]:
    """The tenant's versions and stored files."""
    return (
        rows(database_url, "SELECT version FROM fcon.published_version WHERE tenant_id = %s", context),
        rows(database_url, "SELECT sha256 FROM fcon.stored_file WHERE tenant_id = %s", context),
    )


@pytest.fixture
def sweeper(new_tenant: Callable[[], Context]) -> Context:
    return new_tenant()


def test_an_upload_left_for_a_day_leaves_nothing(
    store: Store, tenant: Context, sweeper: Context, tmp_path: Path, database_url: str
):
    a_cut_off_upload(store, tenant, tmp_path)
    aged(database_url, tenant, "published_version")
    aged(database_url, tenant, "stored_file")

    remove_incomplete_uploads(store, sweeper)

    assert held(database_url, tenant) == ([], [])


def test_an_upload_of_today_is_kept(store: Store, tenant: Context, sweeper: Context, tmp_path: Path, database_url: str):
    checksum = a_cut_off_upload(store, tenant, tmp_path)

    remove_incomplete_uploads(store, sweeper)

    assert held(database_url, tenant) == ([("1.3",)], [(checksum,)])


def test_a_published_version_is_never_removed(
    store: Store, tenant: Context, sweeper: Context, tmp_path: Path, database_url: str
):
    file = a_package_file(tmp_path)
    registry = Registry(store, "staging", None, Fetching(index_opener(proxies={})))
    publish(
        registry, Caller(tenant, Role.OPERATOR), Upload("shop-flows", "1.3", file.checksum, file.length, file.chunks())
    )
    aged(database_url, tenant, "published_version", hours=48)
    aged(database_url, tenant, "stored_file", hours=48)

    remove_incomplete_uploads(store, sweeper)

    assert held(database_url, tenant) == ([("1.3",)], [(file.checksum,)])


def test_a_file_left_incomplete_with_no_version_is_removed(
    store: Store, tenant: Context, sweeper: Context, database_url: str
):
    with pytest.raises(ConnectionResetError):
        PostgresStorage(store, tenant).write("c" * 64, FailingBody(ConnectionResetError("gone")), 10)
    aged(database_url, tenant, "stored_file")

    remove_incomplete_uploads(store, sweeper)

    assert held(database_url, tenant) == ([], [])


def test_a_file_a_version_still_names_is_kept(
    store: Store, tenant: Context, sweeper: Context, tmp_path: Path, database_url: str
):
    checksum = a_cut_off_upload(store, tenant, tmp_path)
    aged(database_url, tenant, "stored_file")

    remove_incomplete_uploads(store, sweeper)

    assert held(database_url, tenant) == ([("1.3",)], [(checksum,)])


def test_a_removal_is_logged_under_the_registrys_logger(
    store: Store, tenant: Context, sweeper: Context, tmp_path: Path, database_url: str, caplog: pytest.LogCaptureFixture
):
    a_cut_off_upload(store, tenant, tmp_path)
    aged(database_url, tenant, "published_version")
    aged(database_url, tenant, "stored_file")

    with caplog.at_level(logging.INFO, logger="fcon.registry"):
        remove_incomplete_uploads(store, sweeper)

    lines = [record.getMessage() for record in caplog.records if tenant.tenant_id in record.getMessage()]
    assert lines == [f"tenant {tenant.tenant_id}: shop-flows 1.3: an upload left incomplete for a day, removed"]


def test_a_removal_is_audited(store: Store, tenant: Context, sweeper: Context, tmp_path: Path, database_url: str):
    a_cut_off_upload(store, tenant, tmp_path)
    aged(database_url, tenant, "published_version")

    remove_incomplete_uploads(store, sweeper)

    audited = rows(
        database_url,
        "SELECT table_name FROM fcon.audit WHERE tenant_id = %s AND action = 'delete' ORDER BY table_name",
        tenant,
    )
    assert audited == [("fcon.published_version",), ("fcon.stored_file",)]


def test_a_file_named_by_a_version_is_not_removed_by_the_storage(
    store: Store, tenant: Context, tmp_path: Path, database_url: str
):
    checksum = a_cut_off_upload(store, tenant, tmp_path)

    PostgresStorage(store, tenant).remove(checksum)

    assert held(database_url, tenant) == ([("1.3",)], [(checksum,)])
