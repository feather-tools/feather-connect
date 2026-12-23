# fcon-template-sap-product-feed

Feather Connect's template *SAP product feed*: a complete project that reads SAP S/4HANA's
products and selling prices through the connector for SAP S/4HANA through SAP Integration Suite
(CPI) and writes them into a Postgres database, a table of products and a table of prices. Start a
project from it in an empty folder:

```
fcon new --template sap-product-feed
```

The copy is yours: it names its folder's package, and a later version of this template never
changes it. Its own README is the guide, from the first run to a worker on a server.

The template is found through the entry point group `fcon.templates`; the project is the folder
`project/` of the module `fcon_template_sap_product_feed`.

SAP and SAP S/4HANA are trademarks of SAP SE; Postgres and PostgreSQL are trademarks of the
PostgreSQL Community Association of Canada. Feather Connect is not affiliated with or endorsed by
either.
