# fcon-connector-postgres

Feather Connect's connector for Postgres, shown as "Connector for Postgres": it reads Postgres
tables and the rows a query gives, and writes rows into tables (issue #121, R13.3). A flow
package binds it through the `fcon.connectors` entry point (ADR 0041).

Postgres is a trademark of the PostgreSQL Community Association of Canada; this package is not
endorsed by it.
