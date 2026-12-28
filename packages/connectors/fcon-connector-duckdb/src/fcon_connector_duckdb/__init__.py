"""Feather Connect's connector for DuckDB and MotherDuck: the package object a flow binds (issue #213; ADR 0041, 0058).

`package` is the one `ConnectorPackage` the `fcon.connectors` entry point names, shown as "Connector
for DuckDB and MotherDuck". Its connection is `DuckDBSettings`, set apart for the read side and the
write side: a DuckDB file, or a MotherDuck database with its token. Its operations `upsert`,
`replace_slice` and `append` are general: the flow names the table, its key and, for the first two,
how a delete is written. Its streams `table` and `query` are general too: the flow names the table or
the query, the key, and a cursor column with its look-back, or none for full reads. They take the
options the Postgres connector's take, so a flow moves between the two by its connection and table.
Testing a connection opens each side's database and has each operation try the record of changes.
Depends only on the connector kit and DuckDB: never on the server, the command line, another
connector or a flow (R13.16).
"""

from fcon_connector_duckdb.checks import check_opens, check_write
from fcon_connector_duckdb.reading import QuerySource, TableSource
from fcon_connector_duckdb.settings import DuckDBSettings
from fcon_connector_duckdb.writing import Appender, SliceReplacer, TableWriter
from fcon_sdk.kit import Capabilities, ConnectorPackage, Operation, Stream
from fcon_sdk.kit.tables import READ_OPTIONS, WRITE_NEEDS, WRITE_OPTIONS, read_general, write_general

package = ConnectorPackage(
    name="fcon-connector-duckdb",
    system="DuckDB and MotherDuck",
    connection=DuckDBSettings,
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
    check=check_opens,
)

__all__ = ["DuckDBSettings", "package"]
