"""Feather Connect's connector for Postgres: the package object a flow binds (issue #121; ADR 0041).

`package` is the one `ConnectorPackage` the `fcon.connectors` entry point names, shown as
"Connector for Postgres". Its connection is `PostgresSettings`, set apart for the read side and
the write side. Depends only on the connector kit and psycopg: never on the server, the command
line, another connector or a flow (R13.16).
"""

from fcon_connector_postgres.settings import PostgresSettings
from fcon_sdk.kit import Capabilities, ConnectorPackage

package = ConnectorPackage(
    name="fcon-connector-postgres",
    system="Postgres",
    connection=PostgresSettings,
    capabilities=Capabilities(read_modes=("cursor", "full"), repeat_safe="update_by_key"),
)

__all__ = ["PostgresSettings", "package"]
