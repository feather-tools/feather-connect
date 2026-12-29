# fcon-template-api-to-warehouse

Feather Connect's template *API to warehouse*: a complete project that reads a list from a JSON web API, a page at a time and by what changed,
and keeps a copy of each record in a warehouse: a DuckDB file, or a MotherDuck database. It uses only
the built-in connectors for JSON web APIs and for DuckDB; its example reads the simulated ERP 1's materials. Start a project from it in an empty folder:

```
fcon new --template api-to-warehouse
```

The copy is yours: it names its folder's package, and a later version of this template never
changes it. Its own README is the guide, from the first run to a worker on a server.

The template is found through the entry point group `fcon.templates`; the project is the folder
`project/` of the module `fcon_template_api_to_warehouse`.
