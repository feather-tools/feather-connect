# fcon-template-table-to-warehouse

Feather Connect's template *Table to warehouse*: a complete project that reads a Postgres table by what changed and keeps a copy of each row in a
warehouse: a DuckDB file, or a MotherDuck database. It uses only the built-in connectors for Postgres
and for DuckDB, and brings a sample table of orders to try it on. Start a project from it in an empty folder:

```
fcon new --template table-to-warehouse
```

The copy is yours: it names its folder's package, and a later version of this template never
changes it. Its own README is the guide, from the first run to a worker on a server.

The template is found through the entry point group `fcon.templates`; the project is the folder
`project/` of the module `fcon_template_table_to_warehouse`.

Postgres and PostgreSQL are trademarks of the PostgreSQL Community Association of Canada. Feather
Connect is not affiliated with or endorsed by it.
