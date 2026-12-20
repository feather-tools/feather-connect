"""Fixtures of the Postgres connector's inner tests: a shop's database of their own, a schema per test, a context.

`shop_url` is the address of `<FCON_DATABASE_URL's database>_pg_connector` on the same server,
made the first time a session needs it (design decision 8). `shop` gives each test a schema of
its own in it, `s_<hex>`, with helpers to run SQL, read a table back, make a side's settings and
create the record of changes; the schema is dropped afterwards. `login_role` makes a login role
with fewer rights, dropped afterwards. `context` makes a connector's `ctx` with a fixed clock; `upsert`, `delete` and `block` make the changes and blocks a delivery
sends, with the keys the hub gives them. A test
that uses any of them carries the `database` mark: with no server running it fails, never skips.
"""

import logging
import os
import secrets
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from typing import Any, LiteralString, cast

import psycopg
import pytest
from psycopg import conninfo, sql
from psycopg.rows import dict_row

from fcon_cli.settings import ENV_FILE, read_env_file
from fcon_connector_postgres import PostgresSettings
from fcon_sdk.changes import BlockKind, Change, ChangeBlock, Record
from fcon_sdk.core.keys import block_key, change_id, idem_key
from fcon_sdk.engine.clock import ControlledClock
from fcon_sdk.engine.context import RunContext
from fcon_sdk.values import Partition

REPO_ROOT = Path(__file__).resolve().parents[4]
NOW = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)  # the tests' clock


def _server_url() -> str:
    """FCON_DATABASE_URL, from the environment or the repo's .env; fails the test, saying how, when it is unset."""
    variables = {**read_env_file(REPO_ROOT / ENV_FILE), **os.environ}
    if url := variables.get("FCON_DATABASE_URL"):
        return url
    pytest.fail("FCON_DATABASE_URL is not set (environment or .env); start the database: docker compose up -d")


@pytest.fixture(scope="session")
def shop_url() -> str:
    """The address of the connector tests' own database, `<database>_pg_connector`, made when missing."""
    server = _server_url()
    name = f"{conninfo.conninfo_to_dict(server)['dbname']}_pg_connector"
    with psycopg.connect(server, autocommit=True, connect_timeout=5) as admin:
        found = admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
        if found is None:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    return conninfo.make_conninfo(server, dbname=name)


class Shop:
    """A test's schema in the shop's database: runs SQL as the server's owner, reads tables back, makes settings."""

    def __init__(self, url: str, schema: str) -> None:
        self.url = url
        self.schema = schema

    def table(self, name: str) -> str:
        """A table of the test's schema, as a flow names it: `s_<hex>.<name>`."""
        return f"{self.schema}.{name}"

    def execute(self, statement: str, params: tuple[object, ...] = ()) -> None:
        """Runs `statement` in the test's schema, as the server's owner, and commits."""
        with psycopg.connect(self.url, autocommit=True) as connection:
            connection.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(self.schema)))
            connection.execute(cast(LiteralString, statement), params)

    def rows(self, query: str) -> list[dict[str, Any]]:
        """The rows `query` gives in the test's schema, as mappings."""
        with psycopg.connect(self.url) as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(self.schema)))
            return cursor.execute(cast(LiteralString, query)).fetchall()

    def create_change_table(self) -> None:
        """Creates the record of changes in the test's schema from the SQL the package ships, renamed as an operator would."""
        shipped = (files("fcon_connector_postgres") / "change_table.sql").read_text()
        self.execute(shipped.replace("public.fcon_change", self.table("fcon_change")))

    def settings(self, **given: str) -> PostgresSettings:
        """A side's settings for the shop's database as its owner, TLS off, the record of changes in the test's schema."""
        address = conninfo.conninfo_to_dict(self.url)
        environment: Mapping[str, str] = {
            "host": str(address["host"]),
            "port": str(address.get("port", 5432)),
            "database": str(address["dbname"]),
            "user": str(address["user"]),
            "tls_mode": "disable",
            "change_table": self.table("fcon_change"),
        } | {name: value for name, value in given.items() if name != "password"}
        password = given.get("password", str(address.get("password", "")))
        return PostgresSettings.resolve(environment=environment, secrets={"password": password}).values


@pytest.fixture
def shop(shop_url: str) -> Iterator[Shop]:
    """A schema of the test's own in the shop's database, dropped with everything in it afterwards."""
    schema = f"s_{secrets.token_hex(4)}"
    with psycopg.connect(shop_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    try:
        yield Shop(shop_url, schema)
    finally:
        with psycopg.connect(shop_url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


type MakeRole = Callable[[], tuple[str, str]]


@pytest.fixture
def login_role(shop: Shop) -> Iterator[MakeRole]:
    """A maker of login roles with no rights but to use the test's schema, each dropped afterwards."""
    made: list[str] = []

    def make() -> tuple[str, str]:
        """A new role's name and password; it may sign in and use the schema, nothing more."""
        name, password = f"fcon_pg_test_{secrets.token_hex(3)}", secrets.token_hex(12)
        with psycopg.connect(shop.url, autocommit=True) as admin:
            admin.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(name), sql.Literal(password))
            )
            admin.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(*map(sql.Identifier, (shop.schema, name))))
        made.append(name)
        return name, password

    yield make
    with psycopg.connect(shop.url, autocommit=True) as admin:
        for name in made:
            admin.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(name)))
            admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(name)))


type MakeContext = Callable[..., RunContext]


@pytest.fixture
def context() -> MakeContext:
    """A maker of a connector's `ctx`: given settings, the tests' clock unless given one, a logger of its own."""

    def make(settings: PostgresSettings, clock: ControlledClock | None = None) -> RunContext:
        """The `ctx` of one call with `settings`."""
        return RunContext(settings, logging.getLogger("fcon.flow.postgres-test"), clock or ControlledClock(NOW))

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
