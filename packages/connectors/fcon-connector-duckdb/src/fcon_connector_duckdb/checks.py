"""The DuckDB package's self-check: each side opens its database; each operation tries the record of changes (R13.1).

`check_opens` is the package's `check`, run once per side with that side's settings; `check_write`
is each operation's, run on the write side: it writes a row to the record of changes and rolls it
back, so a missing table, or a file that may only be read, is found before a delivery writes. Both
raise `Fail` with why, a busy file included, so the test's line says it plainly.
"""

from collections.abc import Generator
from contextlib import contextmanager

from fcon_connector_duckdb import change_table
from fcon_connector_duckdb.change_table import Writing
from fcon_connector_duckdb.connecting import Connection, connected
from fcon_connector_duckdb.errors import Where
from fcon_connector_duckdb.settings import side_settings
from fcon_sdk.changes import ChangeBlock, Fail, Retry
from fcon_sdk.connectors import Context
from fcon_sdk.values import Partition

# The block a write check records, rolled back: never a delivery's.
PROBE = ChangeBlock("fcon-self-check", 0, Partition({}), "changes", "fcon-self-check:0", ())


def check_opens(ctx: Context) -> None:
    """Opens the side's database, signing in to MotherDuck, and asks for one row; raises `Fail` with why it could not."""
    with _checked(ctx, "the database", read_only=True) as connection:
        connection.execute("SELECT 1").fetchone()


def check_write(ctx: Context) -> None:
    """Writes a row to the record of changes on the write side and rolls it back; raises `Fail` with why it could not."""
    settings = side_settings(ctx)
    with _checked(ctx, f"the record of changes {settings.change_table}", read_only=False) as connection:
        change_table.require(connection, settings)
        connection.begin()
        change_table.record_block(Writing(connection, settings, PROBE, ctx.clock()), "fcon-self-check")
        connection.rollback()


@contextmanager
def _checked(ctx: Context, subject: str, *, read_only: bool) -> Generator[Connection]:
    """A connection for a check, a passing problem raised as `Fail` too: a check is tried once."""
    settings = side_settings(ctx)
    try:
        with connected(ctx, settings, Where(settings, subject), read_only=read_only) as connection:
            yield connection
    except Retry as err:
        raise Fail(err.reason) from None
