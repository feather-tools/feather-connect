"""Feather Connect's connector for Postgres: the package object a flow binds (issue #121; ADR 0041).

`package` is the one `ConnectorPackage` the `fcon.connectors` entry point names, shown as
"Connector for Postgres". Its connection is `PostgresSettings`, set apart for the read side and
the write side. Its streams `table` and `query` are general: the flow names the table or the
query, the key, and a cursor column with its look-back, or none for full reads (design decision 1).
Its operations `upsert`, `replace_slice` and `append` are general too: the flow names the table
and its key, and for the first two how a delete is written (design decisions 2 and 4).
Testing a connection signs each side in and has each operation try the record of changes (design 8).
Depends only on the connector kit and psycopg: never on the server, the command line, another
connector or a flow (R13.16).
"""

from collections.abc import Mapping
from datetime import timedelta
from typing import cast

from fcon_connector_postgres.checks import check_sign_in, check_write
from fcon_connector_postgres.reading import QuerySource, TableSource
from fcon_connector_postgres.settings import PostgresSettings
from fcon_connector_postgres.writing import Appender, SliceReplacer, TableWriter
from fcon_sdk.change_detection import Cursor, Full
from fcon_sdk.kit import Capabilities, ConnectorPackage, General, Operation, Stream

READ_OPTIONS = ("key", "cursor", "overlap", "delete_cap", "block_size")  # what a flow may set on either stream
WRITE_OPTIONS = ("table", "key", "deletes", "soft_column")  # what a flow may set on upsert and replace_slice
WRITE_NEEDS = ("table", "key")


def _read_general(options: Mapping[str, object]) -> General:
    """A stream's key and how change is found, from the flow's options: by its cursor column, else full reads."""
    cursor = cast(str | None, options.get("cursor"))
    if cursor is None:
        return General(str(options["key"]), Full(cast(float, options.get("delete_cap", 0.2))))
    return General(str(options["key"]), Cursor(cursor, cast(timedelta | None, options.get("overlap"))))


def _write_general(options: Mapping[str, object]) -> General:
    """An operation's key, from the flow's options."""
    return General(str(options["key"]))


package = ConnectorPackage(
    name="fcon-connector-postgres",
    system="Postgres",
    connection=PostgresSettings,
    capabilities=Capabilities(read_modes=("cursor", "full"), repeat_safe="update_by_key"),
    streams=(
        Stream(
            "table", TableSource, general=_read_general, needs=("table", "key"), overridable=("table", *READ_OPTIONS)
        ),
        Stream("query", QuerySource, general=_read_general, needs=("sql", "key"), overridable=("sql", *READ_OPTIONS)),
    ),
    operations=(
        Operation(
            "upsert",
            TableWriter,
            general=_write_general,
            needs=WRITE_NEEDS,
            overridable=WRITE_OPTIONS,
            check_write=check_write,
        ),
        Operation(
            "replace_slice",
            SliceReplacer,
            general=_write_general,
            needs=WRITE_NEEDS,
            overridable=(*WRITE_OPTIONS, "time_column"),
            check_write=check_write,
        ),
        Operation(
            "append",
            Appender,
            general=_write_general,
            needs=WRITE_NEEDS,
            overridable=WRITE_NEEDS,
            check_write=check_write,
        ),
    ),
    check=check_sign_in,
)

__all__ = ["PostgresSettings", "package"]
