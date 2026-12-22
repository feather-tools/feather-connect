"""The Postgres package's self-check: each side signs in; each operation tries the record of changes (design 8; R13.1).

`check_sign_in` is the package's `check`, run once per side with that side's settings;
`check_write` is each operation's, run on the write side: it writes a row to the record of
changes and rolls it back, so a missing table or a missing right is found before a delivery
writes. Both raise `Fail` with why, a passing problem included, so the test's line says it plainly.
"""

from collections.abc import Generator
from contextlib import contextmanager

from fcon_connector_postgres import change_table
from fcon_connector_postgres.change_table import Writing
from fcon_connector_postgres.connecting import Connection, connected, side_settings
from fcon_connector_postgres.errors import Where
from fcon_sdk.changes import ChangeBlock, Fail, Retry
from fcon_sdk.connectors import Context
from fcon_sdk.values import Partition

# The block a write check records, rolled back: never a delivery's.
PROBE = ChangeBlock("fcon-self-check", 0, Partition({}), "changes", "fcon-self-check:0", ())


def check_sign_in(ctx: Context) -> None:
    """Signs in with the side's settings and asks Postgres for one row; raises `Fail` with why it could not."""
    with _checked(ctx, Where(None, side_settings(ctx), None, about="the sign-in")) as connection:
        connection.execute("SELECT 1")


def check_write(ctx: Context) -> None:
    """Writes a row to the record of changes on the write side and rolls it back; raises `Fail` with why it could not."""
    settings = side_settings(ctx)
    where = Where("write", settings, None, about=f"the record of changes {settings.change_table}")
    with _checked(ctx, where) as connection:
        change_table.require(connection, settings)
        with connection.transaction(force_rollback=True):
            change_table.record_block(Writing(connection, settings, PROBE, ctx.clock()), "fcon-self-check")


@contextmanager
def _checked(ctx: Context, where: Where) -> Generator[Connection]:
    """A connection for a check, a passing problem raised as `Fail` too: a check is tried once."""
    try:
        with connected(ctx, where) as connection:
            yield connection
    except Retry as err:
        raise Fail(err.reason) from None
