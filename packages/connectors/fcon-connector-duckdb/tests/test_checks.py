"""Testing a DuckDB connection: each side opens its database; each operation writes the record of changes and keeps nothing.

Spec: duckdb-connector, "Testing a DuckDB connection opens the database and checks the record of
changes" and "The connection's settings choose a file or MotherDuck"; connector-packages, the self-check.
"""

import io
import sys
from pathlib import Path

import pytest

from fcon_connector_duckdb import connecting, package
from fcon_sdk.boundary.context import Wire
from fcon_sdk.boundary.self_check import CheckLine, SideValues, check_lines

from .conftest import Shop
from .test_connecting import held


def _lines(database: object) -> list[CheckLine]:
    side = SideValues({"environment": {"database": str(database)}}, {})
    return check_lines(package, {"read": side, "write": side}, Wire(io.BytesIO(), io.BytesIO()))


def test_every_operation_is_checked_without_writing(shop: Shop):
    shop.create_change_table()

    lines = _lines(shop.path)

    assert [(line.name, line.outcome) for line in lines] == [
        ("read", "ok"),
        ("write", "ok"),
        ("table", "not_tried"),
        ("query", "not_tried"),
        ("upsert", "ok"),
        ("replace_slice", "ok"),
        ("append", "ok"),
    ]
    assert shop.rows("FROM fcon_change") == []


def test_a_missing_record_of_changes_is_named_in_the_test(shop: Shop):
    [upsert] = [line for line in _lines(shop.path) if line.name == "upsert"]

    assert (upsert.outcome, upsert.reason) == (
        "failed",
        (
            "the record of changes main.fcon_change is missing: create it with the SQL in the package's README "
            "(fcon_connector_duckdb/change_table.sql)"
        ),
    )


def test_motherduck_without_its_token_fails_both_sides():
    [read, write, *_] = _lines("md:shop")

    said = "MotherDuck needs an access token: set the side's secret motherduck-token"
    assert [(read.outcome, read.reason), (write.outcome, write.reason)] == [("failed", said), ("failed", said)]


def test_a_missing_file_fails_the_test_and_is_not_made(tmp_path: Path):
    [read, *_] = _lines(tmp_path / "shop.duckdb")

    assert read.outcome == "failed" and read.reason is not None and read.reason.startswith("there is no file ")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(sys.platform == "win32", reason="DuckDB for Windows names nobody who holds a file")
def test_a_busy_file_fails_the_test_naming_who_holds_it(shop: Shop, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(connecting, "BUSY_WAIT_S", 0.2)

    with held(shop) as program:
        [read, *_] = _lines(shop.path)

    assert read.outcome == "failed" and read.reason is not None
    assert read.reason.endswith(f"(process {program.pid}) has it open")
