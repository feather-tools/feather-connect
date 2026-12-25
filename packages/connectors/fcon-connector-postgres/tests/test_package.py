"""The Postgres connector package as a flow package's host finds it (spec: postgres-connector; ADR 0041; design decision 6).

The `fcon.connectors` entry point gives the package object, shown as "Connector for Postgres";
its connection's settings say what an operator sets for each side.
"""

from datetime import timedelta
from pathlib import Path

import pytest

import fcon_sdk as fc
from fcon_connector_postgres import PostgresSettings, package
from fcon_connector_postgres.reading import QuerySource, TableSource
from fcon_connector_postgres.writing import Appender, SliceReplacer, TableWriter
from fcon_sdk.boundary.self_check import installed_package
from fcon_sdk.change_detection import Cursor, Full
from fcon_sdk.connectors import implements
from fcon_sdk.errors import FlowCodeError


def test_the_entry_point_gives_the_connector_for_postgres():
    found = installed_package("fcon-connector-postgres")

    assert (found, found.display_name) == (package, "Connector for Postgres")


def test_a_side_given_its_address_and_user_checks_the_certificate_and_keeps_its_changes_in_fcon_change():
    side = PostgresSettings.resolve(
        environment={"host": "db.example.test", "database": "shop", "user": "reader"},
        secrets={"password": "a-password"},
    ).values

    assert isinstance(side, PostgresSettings)
    assert (side.port, side.tls_mode, side.change_table) == (5432, "verify-full", "public.fcon_change")
    assert isinstance(side.password, fc.Secret) and side.password.reveal() == "a-password"


def test_the_table_stream_takes_its_key_and_cursor_from_the_flow():
    source = package.stream(
        "table",
        connection="shop-db",
        table="orders",
        key="order_id",
        cursor="updated_at",
        overlap=timedelta(minutes=10),
    )

    assert isinstance(source, TableSource) and source.binding is not None
    assert (source.binding.key, source.binding.change) == ("order_id", Cursor("updated_at", timedelta(minutes=10)))


def test_a_stream_without_a_cursor_is_read_whole_with_the_flows_delete_cap():
    source = package.stream("query", connection="shop-db", sql="SELECT 1 AS id", key="id", delete_cap=0.5)

    assert isinstance(source, QuerySource) and source.binding is not None
    assert source.binding.change == Full(0.5)


def test_both_streams_can_fetch_a_record_by_its_key():
    table = package.stream("table", connection="shop-db", table="orders", key="order_id")
    query = package.stream("query", connection="shop-db", sql="SELECT 1 AS id", key="id")

    assert implements(table, "fetch") and implements(query, "fetch")  # what the catalog and `fcon check` go by


def test_a_stream_without_its_key_is_refused():
    with pytest.raises(FlowCodeError, match="the stream table needs a key from the flow"):
        package.stream("table", connection="shop-db", table="orders")


def test_the_upsert_operation_deletes_as_the_flow_chose():
    writer = package.operation(
        "upsert", connection="shop-db", table="order_copy", key="order_id", deletes="soft", soft_column="gone_at"
    )

    assert isinstance(writer, TableWriter) and writer.binding is not None
    assert (writer.binding.key, writer.deletes, writer.soft_column) == ("order_id", "soft", "gone_at")


def test_the_replace_slice_operation_takes_the_slices_time_column():
    replacer = package.operation(
        "replace_slice", connection="shop-db", table="order_copy", key="order_id", time_column="ordered_at"
    )

    assert isinstance(replacer, SliceReplacer) and replacer.time_column == "ordered_at"


def test_the_append_operation_skips_deletes():
    appender = package.operation("append", connection="shop-db", table="order_log", key="order_id")

    assert isinstance(appender, Appender)
    assert (appender.deletes, Appender.deletes, appender.repeat_safe) == ("skip", "skip", "same_transaction")


def test_an_operation_without_its_table_is_refused():
    with pytest.raises(FlowCodeError, match="the operation upsert needs a table from the flow"):
        package.operation("upsert", connection="shop-db", key="order_id")


def _statements(sql: str) -> list[str]:
    """The SQL's lines without comments and blank lines, each trimmed of trailing space."""
    lines = (line.split("--", 1)[0].rstrip() for line in sql.splitlines())
    return [line for line in lines if line.strip()]


def test_the_readmes_sql_is_the_change_table_the_package_ships():
    root = Path(__file__).parent.parent
    readme = (root / "README.md").read_text(encoding="utf-8")
    shown = readme.split("```sql\n", 1)[1].split("```", 1)[0]
    shipped = (root / "src" / "fcon_connector_postgres" / "change_table.sql").read_text(encoding="utf-8")

    assert [line for line in _statements(shown) if not line.startswith("GRANT")] == _statements(shipped)


def test_the_shipped_sql_creates_the_record_of_changes_a_side_names_unless_set():
    shipped = (Path(__file__).parent.parent / "src" / "fcon_connector_postgres" / "change_table.sql").read_text()
    side = PostgresSettings.resolve(
        environment={"host": "db.example.test", "database": "shop", "user": "writer"}, secrets={"password": "p"}
    ).values

    assert f"CREATE TABLE {side.change_table} (" in _statements(shipped)
