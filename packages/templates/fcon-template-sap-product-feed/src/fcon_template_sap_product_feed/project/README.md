# SAP product feed

A Feather Connect project started from the template `sap-product-feed`: it reads SAP S/4HANA's
products and selling prices through SAP Integration Suite (CPI) and writes them into a Postgres
database, a table of products and a table of prices. It is yours to change: a later version of
the template never changes it.

> Draft: the step-by-step guide, from the first run to a worker on a server, is being written
> (issue #125). What follows is enough for a first local run.

## What it does

| Flow | Reads | Sends to | Table, by key |
|---|---|---|---|
| `products-feed` | the dataset `products`: SAP's products, by SAP's change time | the route `products-to-postgres` | `products`, by `product` |
| `prices-feed` | the dataset `prices`: SAP's selling prices, one slice per sales area | the route `prices-to-postgres` | `prices`, by `price_key` |

- Both flows run every 15 minutes; an operator changes that on the server, and can clear it back.
- Each read starts where the last one stopped, less 10 minutes, so a change SAP commits late is
  still read.
- The hub keeps every barcode and every price SAP gives. The products' route sends each product
  with its *till barcode*: the barcode SAP marks main for the base unit, else the base unit's
  first, else none. The prices' route sends only the *general prices*, those for every customer
  of a sales area, each validity as a row; a price for one customer, a price list or a blocked
  price is left out.
- The sales areas read are the rows of `SALES_AREAS` in `src/sap_product_feed/flows.py`: add one
  for each of yours.
- A product or price deleted in SAP stays in the database.

## Files

```
pyproject.toml            the package; Feather Connect's packages from the local package index
fcon.toml                 the settings, in git: ERP 1's and a local Postgres's addresses, no secret
fcon.local.example.toml   copy it to fcon.local.toml (git-ignored): the secrets and your own values
src/sap_product_feed/     the flows and the routes' transforms (flows.py)
tests/                    the tests, with simulated SAP records: fcon test
sql/tables.sql            the tables products and prices
```

## A first run, against ERP 1

ERP 1 is the simulated SAP S/4HANA of Feather Connect's checkout. In PowerShell, with the
checkout in `$checkout`:

```powershell
function fcon { uv run --project $checkout fcon @args }   # Feather Connect's own fcon

uv run --project "$checkout\simulator" fcon-simulator     # ERP 1, in a second window
fcon check
fcon test
```

Make the tables in the shop's database with `sql/tables.sql`, and the Postgres package's record
of changes beside them (the file says how). Copy `fcon.local.example.toml` to `fcon.local.toml`
and give the database user's password. ERP 1's token address is plain http, so allow a sign-in
there for this window, then run the flows:

```powershell
$env:FCON_SIGN_IN_ALLOW_HTTP = "true"
fcon run products-feed
fcon run prices-feed
```

The shop's tables then hold ERP 1's five products, FG-1001 "Espresso machine" among them with the
barcode 8900000010011, and their general prices.
