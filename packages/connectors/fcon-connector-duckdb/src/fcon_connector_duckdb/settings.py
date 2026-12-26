"""What an operator sets for a DuckDB connection, once for each side (connector-duckdb, design decision 4; R13.20).

`database` says which: a DuckDB file's full path, or `md:<name>` for a MotherDuck database, DuckDB's
own way to name one. `motherduck-token`, that account's access token, is needed only there.
`change_table` is the table of the same database where the write side keeps its record of changes
(ADR 0042).
"""

from typing import cast

import fcon_sdk as fc
from fcon_sdk.connectors import Context

MOTHERDUCK = "md:"  # how a MotherDuck database's name starts


class DuckDBSettings(fc.Settings):
    """The DuckDB file or MotherDuck database a side uses, its access token for MotherDuck, and its record of changes."""

    database: str
    motherduck_token: fc.Secret | None = fc.Secret("motherduck-token")
    change_table: str = "main.fcon_change"

    @property
    def is_motherduck(self) -> bool:
        """Whether the database is MotherDuck's, by its name; else it is a file."""
        return self.database.startswith(MOTHERDUCK)


def side_settings(ctx: Context) -> DuckDBSettings:
    """The side's settings the hub gave the call: always the package's connection's, for a bound part."""
    return cast(DuckDBSettings, ctx.settings)
