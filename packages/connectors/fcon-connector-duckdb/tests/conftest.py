"""Fixtures of the DuckDB connector's inner tests: a shop's DuckDB file, a context, the changes a delivery sends.

`shop` gives each test a file of its own in its temporary folder, with helpers to run SQL, read a
table back, make a side's settings and create the record of changes from the SQL the package ships.
`context` makes a connector's `ctx` with a fixed clock; `upsert`, `delete` and `block` make the
changes and blocks a delivery sends, with the keys the hub gives them. No test needs a server.
"""

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from typing import Any

import duckdb
import pytest

from fcon_connector_duckdb import DuckDBSettings
from fcon_sdk.changes import BlockKind, Change, ChangeBlock, Record
from fcon_sdk.core.keys import block_key, change_id, idem_key
from fcon_sdk.engine.clock import ControlledClock
from fcon_sdk.engine.context import RunContext
from fcon_sdk.values import Partition

NOW = datetime(2026, 12, 26, 9, 0, tzinfo=UTC)  # the tests' clock


class Shop:
    """A test's DuckDB file: runs SQL on it, reads tables back, makes a side's settings."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def execute(self, statement: str, params: list[object] | None = None) -> None:
        """Runs `statement` on the file, in UTC, and closes it."""
        with duckdb.connect(str(self.path)) as connection:
            connection.execute("SET TimeZone = 'UTC'")
            connection.execute(statement, params)

    def rows(self, query: str) -> list[dict[str, Any]]:
        """The rows `query` gives, as mappings."""
        with duckdb.connect(str(self.path), read_only=True) as connection:
            connection.execute("SET TimeZone = 'UTC'")
            found = connection.execute(query)
            names = [column[0] for column in found.description or []]
            return [dict(zip(names, row, strict=True)) for row in found.fetchall()]

    def create_change_table(self, name: str = "main.fcon_change") -> None:
        """Creates the record of changes from the SQL the package ships, renamed as an operator would."""
        shipped = (files("fcon_connector_duckdb") / "change_table.sql").read_text(encoding="utf-8")
        self.execute(shipped.replace("main.fcon_change", name))

    def settings(self, **given: str) -> DuckDBSettings:
        """A side's settings for the file, or as `given`."""
        return DuckDBSettings.resolve(environment={"database": str(self.path), **given}).values


@pytest.fixture
def shop(tmp_path: Path) -> Shop:
    """A DuckDB file of the test's own, made empty."""
    made = Shop(tmp_path / "shop.duckdb")
    made.execute("SELECT 1")
    return made


type MakeContext = Callable[..., RunContext]


@pytest.fixture
def context() -> MakeContext:
    """A maker of a connector's `ctx`: given settings, the tests' clock unless given one, a logger of its own."""

    def make(settings: DuckDBSettings, clock: ControlledClock | None = None) -> RunContext:
        """The `ctx` of one call with `settings`."""
        return RunContext(settings, logging.getLogger("fcon.flow.duckdb-test"), clock or ControlledClock(NOW))

    return make


DELIVERY = "delivery-1"  # the tests' delivery


def upsert(record: Record, *, key: str = "order_id", block_no: int = 0, delivery: str = DELIVERY) -> Change:
    """The upsert of `record` in a block of the delivery, keyed by its `key` field."""
    source_key = str(record[key])
    piece = change_id(source_key)
    return Change(piece, "upsert", source_key, record, idem_key(block_key(delivery, block_no), piece))


def delete(source_key: str, *, block_no: int = 0, delivery: str = DELIVERY) -> Change:
    """The delete of the record with that key in a block of the delivery."""
    piece = change_id(source_key)
    return Change(piece, "delete", source_key, None, idem_key(block_key(delivery, block_no), piece))


def block(
    *changes: Change,
    block_no: int = 0,
    delivery: str = DELIVERY,
    kind: BlockKind = "changes",
    partition: Partition | None = None,
) -> ChangeBlock:
    """A block of the delivery holding `changes`, of the whole dataset unless given its slice."""
    return ChangeBlock(
        delivery, block_no, partition or Partition({}), kind, block_key(delivery, block_no), tuple(changes)
    )
