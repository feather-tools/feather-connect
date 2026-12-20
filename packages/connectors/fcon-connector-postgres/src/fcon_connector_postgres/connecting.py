"""Opening a side's connection: one psycopg connection per read or block, TLS by mode, closed after (design 3 and 6).

`connected` gives a connection made from a side's `PostgresSettings`, with Postgres's errors turned
into `Retry` or `Fail` and logged (`fcon_connector_postgres.errors`). A read side's connection is
read-only and repeatable-read, whatever its user may do (R13.20). The password is revealed only
here, for the connection. `identifier` quotes a table's name, schema-qualified or not, so no name
is ever formatted into SQL as text (Threats). No pool: a host is short-lived (design 6).
"""

from collections.abc import Generator
from contextlib import contextmanager
from typing import cast

import psycopg
from psycopg import IsolationLevel, conninfo, sql

from fcon_connector_postgres.errors import Where, reported
from fcon_connector_postgres.settings import PostgresSettings
from fcon_sdk.connectors import Context

CONNECT_TIMEOUT_S = 10  # design decision 6
APPLICATION_NAME = "fcon"  # what Postgres shows for Feather Connect's sessions (convention 10)

type Connection = psycopg.Connection[tuple[object, ...]]


def side_settings(ctx: Context) -> PostgresSettings:
    """The side's settings the hub gave the call: always the package's connection's, for a bound part."""
    return cast(PostgresSettings, ctx.settings)


def connection_options(settings: PostgresSettings) -> dict[str, str | int]:
    """Libpq's options for a side: its address, user and password, TLS by its mode, a timeout and Feather Connect's name.

    `verify-full` checks the certificate against the machine's trusted authorities
    (`sslrootcert=system`, libpq 16 and later) and the host's name.
    """
    options: dict[str, str | int] = {
        "host": settings.host,
        "port": settings.port,
        "dbname": settings.database,
        "user": settings.user,
        "password": settings.password.reveal(),
        "sslmode": settings.tls_mode,
        "connect_timeout": CONNECT_TIMEOUT_S,
        "application_name": APPLICATION_NAME,
    }
    if settings.tls_mode == "verify-full":
        options["sslrootcert"] = "system"
    return options


@contextmanager
def connected(ctx: Context, where: Where) -> Generator[Connection]:
    """A connection for one call on `where`'s side, committed and closed when the block ends, rolled back on an error.

    Raises `Retry` or `Fail` for what Postgres or libpq said, after logging it.
    """
    with (
        reported(ctx, where),
        psycopg.connect(conninfo.make_conninfo("", **connection_options(where.settings))) as connection,
    ):
        if where.side == "read":
            connection.set_read_only(True)
            connection.set_isolation_level(IsolationLevel.REPEATABLE_READ)
        yield connection


def identifier(name: str) -> sql.Identifier:
    """A table's name as SQL, each part quoted: `orders` or `shop.orders`."""
    return sql.Identifier(*name.split("."))
