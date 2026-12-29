# fcon-template-erp-materials-to-pos

Feather Connect's template *ERP materials to POS*: a complete project that reads an ERP's
materials and their prices over its JSON web API and sends them along two routes each: to a point
of sale (POS), as its items and prices, so the tills sell at the ERP's price; and into a Postgres
database, so the prices the tills charged can be checked against the ERP's. It uses only the
built-in connectors for JSON web APIs and for Postgres. Start a project from it in an empty folder:

```
fcon new --template erp-materials-to-pos
```

The copy is yours: it names its folder's package, and a later version of this template never
changes it. Its own README is the guide, from the first run to a worker on a server.

The template is found through the entry point group `fcon.templates`; the project is the folder
`project/` of the module `fcon_template_erp_materials_to_pos`.

Postgres and PostgreSQL are trademarks of the PostgreSQL Community Association of Canada. Feather
Connect is not affiliated with or endorsed by it.
