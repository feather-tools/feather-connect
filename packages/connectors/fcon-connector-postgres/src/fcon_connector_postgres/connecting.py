"""Opening a side's connection: one psycopg connection per read or block, TLS by mode, closed after (design 3 and 6).

`connected` gives a connection made from a side's `PostgresSettings`, with Postgres's errors turned
into `Retry` or `Fail` and logged (`fcon_connector_postgres.errors`). A read side's connection is
read-only and repeatable-read, whatever its user may do (R13.20); every session is in UTC, and
its JSON keeps decimals exact both ways, so a `numeric` in a recorded row is put back as it was.
`verify-full` names a file of the machine's trusted authorities (`trusted_authorities`): the
OpenSSL bundled with psycopg's binary looks for them in a folder no machine has. The password is
revealed only here, for the connection. `identifier` quotes a table's name, schema-qualified or
not, so no name is ever formatted into SQL as text (Threats). No pool: a host is short-lived
(design 6).
"""

import json
import ssl
from collections.abc import Generator
from contextlib import contextmanager
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import cast

import psycopg
from psycopg import IsolationLevel, conninfo, sql
from psycopg.types.json import set_json_dumps, set_json_loads

from fcon_connector_postgres.errors import Where, reported
from fcon_connector_postgres.settings import PostgresSettings
from fcon_sdk.changes import Fail
from fcon_sdk.connectors import Context
from fcon_sdk.core.exact_json import exact_json

CONNECT_TIMEOUT_S = 10  # design decision 6
APPLICATION_NAME = "fcon"  # what Postgres shows for Feather Connect's sessions (convention 10)
# Every call's transaction in UTC, whatever the server's or the user's time zone: a slice's time
# range compared with a date or timestamp column, and a time written without its zone, mean UTC.
# Set as the transaction's first statement, not a startup option, which some poolers refuse.
IN_UTC = "SELECT set_config('TimeZone', 'UTC', true)"
# Where Debian and Ubuntu, Fedora and Red Hat, and Alpine and macOS keep the trusted authorities.
SYSTEM_AUTHORITIES = ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt", "/etc/ssl/cert.pem")
NO_AUTHORITIES = (
    "no trusted certificate authorities on this machine: install the system's CA certificates, "
    "or set SSL_CERT_FILE to a file of them, or set tls_mode to require"
)

type Connection = psycopg.Connection[tuple[object, ...]]


def side_settings(ctx: Context) -> PostgresSettings:
    """The side's settings the hub gave the call: always the package's connection's, for a bound part."""
    return cast(PostgresSettings, ctx.settings)


def connection_options(settings: PostgresSettings) -> dict[str, str | int]:
    """Libpq's options for a side: its address, user and password, TLS by its mode, a timeout, Feather Connect's name.

    `verify-full` checks the certificate against the machine's trusted authorities and the host's
    name. Raises `Fail` when the machine has no trusted authorities.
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
        options["sslrootcert"] = trusted_authorities()
    return options


def trusted_authorities() -> str:
    """The file of the machine's trusted authorities: `SSL_CERT_FILE`, else Python's OpenSSL's, else the system's.

    Raises `Fail`, saying what to do, when none of them is there.
    """
    paths = ssl.get_default_verify_paths()  # its cafile is SSL_CERT_FILE when that file is there
    for candidate in (paths.cafile, paths.openssl_cafile, *SYSTEM_AUTHORITIES):
        if candidate and Path(candidate).is_file():
            return candidate
    raise Fail(NO_AUTHORITIES)


@contextmanager
def connected(ctx: Context, where: Where) -> Generator[Connection]:
    """A connection for one call on `where`'s side, its transaction in UTC, committed and closed when the block ends.

    It is rolled back on an error. Raises `Retry` or `Fail` for what Postgres or libpq said, after logging it.
    """
    with (
        reported(ctx, where),
        psycopg.connect(conninfo.make_conninfo("", **connection_options(where.settings))) as connection,
    ):
        if where.side == "read":
            connection.set_read_only(True)
            connection.set_isolation_level(IsolationLevel.REPEATABLE_READ)
        set_json_dumps(exact_json, connection)
        set_json_loads(partial(json.loads, parse_float=Decimal), connection)
        connection.execute(IN_UTC)
        yield connection


def identifier(name: str) -> sql.Identifier:
    """A table's name as SQL, each part quoted: `orders` or `shop.orders`."""
    return sql.Identifier(*name.split("."))
