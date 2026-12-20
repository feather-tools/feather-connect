"""What an operator sets for a Postgres connection, once for each side (connector-postgres, design decision 6; R13.20).

The read side and the write side each get their own values, so reads run as a user that may only
read. `tls_mode` is `verify-full` unless the operator turns it down: the database's certificate is
checked against the machine's trusted authorities and the host's name. `change_table` is the table
of the operator's database where the write side keeps its record of changes (ADR 0042).
"""

from typing import Literal

import fcon_sdk as fc


class PostgresSettings(fc.Settings):
    """A Postgres database and the user a side signs in as: its address, database, user, password and TLS mode."""

    host: str
    port: int = 5432
    database: str
    user: str
    password: fc.Secret = fc.Secret("password")
    tls_mode: Literal["disable", "require", "verify-full"] = "verify-full"
    change_table: str = "public.fcon_change"
