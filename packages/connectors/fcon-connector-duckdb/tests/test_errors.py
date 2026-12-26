"""What DuckDB said, as Feather Connect passes it on: tried again, failed, never a value quoted (connector-duckdb, Threats)."""

import logging

import duckdb
import pytest

from fcon_connector_duckdb.errors import Where, mapped, message, reported
from fcon_connector_duckdb.settings import DuckDBSettings
from fcon_sdk.changes import Fail, Retry

from .conftest import MakeContext, Shop

WHERE = Where(DuckDBSettings.resolve(environment={"database": "/data/shop.duckdb"}).values, "the table orders")


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (duckdb.ConstraintException('Constraint Error: Duplicate key "email: a"b" violates unique constraint.'),
         "Duplicate key … violates unique constraint."),
        (duckdb.ConversionException("Conversion Error: Could not convert string 'a\n\nLINE 2' to INT32\n\nLINE 1: SELECT 'a'"),
         "Could not convert string … to INT32"),
        (duckdb.InvalidInputException('Invalid Input Error: Could not parse string "a-secret" by its format'),
         "Could not parse string … by its format"),
        (duckdb.ConversionException("Conversion Error: Type VARCHAR with value 'it's' can't be cast to the type INTEGER[]"),
         "Type VARCHAR with value … can't be cast to the type INTEGER[]"),
        (duckdb.CatalogException('Catalog Error: Table with name orders does not exist!\nDid you mean "order"?'),
         "Table with name orders does not exist!"),
    ],
    ids=["constraint", "conversion", "invalid-input", "cast", "catalog"],
)  # fmt: skip
def test_only_the_first_line_is_passed_on_and_no_value(error: duckdb.Error, said: str):
    assert message(error) == said


@pytest.mark.parametrize(
    "error",
    [
        duckdb.TransactionException("TransactionContext Error: Failed to commit: write-write conflict"),
        duckdb.IOException("IO Error: No space left on device"),
        duckdb.HTTPException("HTTP Error: could not reach the server"),
        duckdb.ConnectionException("Connection Error: the connection was closed"),
    ],
)
def test_a_passing_problem_is_tried_again(error: duckdb.Error):
    meant = mapped(error, WHERE)

    assert isinstance(meant, Retry) and meant.reason == f"the table orders: {message(error)}"


def test_a_lasting_problem_fails():
    meant = mapped(duckdb.BinderException("Binder Error: no function of that name"), WHERE)

    assert isinstance(meant, Fail) and meant.reason == "the table orders: no function of that name"


def test_no_memory_left_fails_saying_what_to_change():
    meant = mapped(duckdb.OutOfMemoryException("Out of Memory Error: failed to allocate data"), WHERE)

    assert isinstance(meant, Fail) and "FCON_HOST_MEMORY_MB" in meant.reason


def test_a_file_that_may_not_be_written_part_way_says_what_to_do():
    meant = mapped(duckdb.IOException('IO Error: Cannot open file "/data/shop.duckdb.wal": Permission denied'), WHERE)

    assert isinstance(meant, Fail) and meant.reason.startswith("the worker's user may not open /data/shop.duckdb: ")


def test_a_failed_call_logs_one_line_without_a_value(
    shop: Shop, context: MakeContext, caplog: pytest.LogCaptureFixture
):
    with caplog.at_level(logging.WARNING), pytest.raises(Fail), reported(context(shop.settings()), WHERE):
        duckdb.execute("SELECT CAST('a-secret' AS INTEGER)").fetchall()

    assert [record.getMessage() for record in caplog.records] == [
        "DuckDB at /data/shop.duckdb, the table orders: Could not convert string … to INT32"
    ]
