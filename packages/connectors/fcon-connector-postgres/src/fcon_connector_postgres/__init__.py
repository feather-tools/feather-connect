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

from fcon_connector_postgres.checks import check_sign_in, check_write
from fcon_connector_postgres.reading import QuerySource, TableSource
from fcon_connector_postgres.settings import PostgresSettings
from fcon_connector_postgres.writing import Appender, SliceReplacer, TableWriter
from fcon_sdk.kit import Capabilities, ConnectorPackage, Operation, Stream
from fcon_sdk.kit.tables import READ_OPTIONS, WRITE_NEEDS, WRITE_OPTIONS, read_general, write_general

package = ConnectorPackage(
    name="fcon-connector-postgres",
    system="Postgres",
    connection=PostgresSettings,
    capabilities=Capabilities(read_modes=("cursor", "full"), repeat_safe="update_by_key"),
    streams=(
        Stream(
            "table", TableSource, general=read_general, needs=("table", "key"), overridable=("table", *READ_OPTIONS)
        ),
        Stream("query", QuerySource, general=read_general, needs=("sql", "key"), overridable=("sql", *READ_OPTIONS)),
    ),
    operations=(
        Operation(
            "upsert",
            TableWriter,
            general=write_general,
            needs=WRITE_NEEDS,
            overridable=WRITE_OPTIONS,
            check_write=check_write,
        ),
        Operation(
            "replace_slice",
            SliceReplacer,
            general=write_general,
            needs=WRITE_NEEDS,
            overridable=(*WRITE_OPTIONS, "time_column"),
            check_write=check_write,
        ),
        Operation(
            "append",
            Appender,
            general=write_general,
            needs=WRITE_NEEDS,
            overridable=WRITE_NEEDS,
            check_write=check_write,
        ),
    ),
    check=check_sign_in,
)

__all__ = ["PostgresSettings", "package"]
