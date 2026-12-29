# fcon-template-pos-sales-posting

Feather Connect's template *POS sales posting*: a complete project that reads a point of sale's
(POS) bills, each with its lines, over its JSON web API, and sends them along three routes: to an
ERP as sales, a sale of more than 10,000 only once an approver approves it; into a Postgres
database, as bills with a view of their lines; and into a DuckDB file (or MotherDuck), with a
report of what sold. With the ERP's prices in the same Postgres database, from the template
`erp-materials-to-pos`, a price check lists every sale line charged at a price other than the
ERP's current one. It uses only the built-in connectors for JSON web APIs, Postgres and DuckDB.
Start a project from it in an empty folder:

```
fcon new --template pos-sales-posting
```

The copy is yours: it names its folder's package, and a later version of this template never
changes it. Its own README is the guide, from the first run to a worker on a server.

The template is found through the entry point group `fcon.templates`; the project is the folder
`project/` of the module `fcon_template_pos_sales_posting`.

Postgres and PostgreSQL are trademarks of the PostgreSQL Community Association of Canada; DuckDB is
a trademark of the DuckDB Foundation, and MotherDuck of MotherDuck Corporation. Feather Connect is
not affiliated with or endorsed by any of them.
