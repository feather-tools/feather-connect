# fcon-template-currency-rates

Feather Connect's template *Currency rates*: a complete project that runs on live data. It reads daily currency rates from
[Frankfurter](https://frankfurter.dev/), a free public web API that needs no key, and keeps each rate in a
Postgres table. It uses only the built-in connectors for JSON web APIs and for Postgres. Start a project
from it in an empty folder:

```
fcon new --template currency-rates
```

The copy is yours: it names its folder's package, and a later version of this template never
changes it. Its own README is the guide, from the first run to a worker on a server.

The template is found through the entry point group `fcon.templates`; the project is the folder
`project/` of the module `fcon_template_currency_rates`.

Feather Connect is not affiliated with or endorsed by Frankfurter. Postgres and PostgreSQL are
trademarks of the PostgreSQL Community Association of Canada. Feather Connect is not affiliated with
or endorsed by it.
