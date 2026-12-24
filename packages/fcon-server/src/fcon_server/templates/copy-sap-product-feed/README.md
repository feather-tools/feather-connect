# SAP product feed

A Feather Connect project started from the template `sap-product-feed`: it reads SAP S/4HANA's
products and selling prices through SAP Integration Suite (CPI) and writes them into a Postgres
database, a table of products and a table of prices. It is yours to change: a later version of
the template never changes it.

SAP, SAP S/4HANA and SAP Integration Suite are trademarks or registered trademarks of SAP SE in
Germany and other countries. Feather Connect is not affiliated with, certified or endorsed by SAP SE.

## What it does

| Flow | Reads | Sends to | Table, by key |
|---|---|---|---|
| `products-feed` | the dataset `products`: SAP's products, by SAP's change time | the route `products-to-postgres` | `products`, by `product` |
| `prices-feed` | the dataset `prices`: SAP's selling prices, one slice per sales area | the route `prices-to-postgres` | `prices`, by `price_key` |

- Both flows run every 15 minutes once switched on; an operator changes that on the server, and
  can clear it back to the code's.
- Each read starts where the last one stopped, less 10 minutes, so a change SAP commits late is
  still read.
- The hub keeps every barcode and every price SAP gives. The products' route sends each product
  with its *till barcode*: the barcode SAP marks main for the base unit, else the base unit's
  first, else none. The prices' route sends only the *general prices*, those for every customer
  of a sales area, each validity as a row; a price for one customer, a price list or a blocked
  price is left out. The price in force on a day is the row whose validity holds that day.
- The sales areas read are the rows of `SALES_AREAS` in `src/copy_sap_product_feed/flows.py`: add one
  for each of yours.
- A product or price deleted in SAP stays in the database.

## Files

```
pyproject.toml            the package; Feather Connect's packages from the local package index
fcon.toml                 the settings, in git: ERP 1's and a local Postgres's addresses, no secret
fcon.local.example.toml   copy it to fcon.local.toml (git-ignored): the secrets and your own values
src/copy_sap_product_feed/     the flows and the routes' transforms (flows.py)
tests/                    the tests, with simulated SAP records: fcon test
sql/tables.sql            the tables products and prices
```

## The trial, step by step

The steps are for PowerShell on Windows, with Docker Desktop running and a checkout of Feather
Connect. ERP 1 is the simulated SAP S/4HANA that comes with the checkout; the shop's database is a
database in the checkout's development Postgres (`docker compose up -d` in the checkout, on
`127.0.0.1:5442`). Part 1 runs the flows on your machine; part 2 publishes them to a server and
lets a worker run them every 15 minutes.

### Part 1: run it on your machine

**1. Name the checkout, and the `fcon` command.** In every new PowerShell window:

```powershell
$checkout = "D:\path\to\feather-connect"                  # your checkout
function fcon { uv run --project $checkout fcon @args }    # Feather Connect's own fcon
```

**2. Start ERP 1 and the local package index**, each in a window of its own, and leave them
running. The index serves Feather Connect's packages, which are not on a public index yet (issue
#170); it builds them first, which takes a minute.

```powershell
docker compose -f "$checkout\simulator\compose.yaml" up --build    # ERP 1 on http://127.0.0.1:8131
```

```powershell
uv run --project $checkout "$checkout\scripts\product_index.py"   # http://127.0.0.1:8140/
```

**3. Copy the template** into an empty folder. The project is named after the folder, so name it
with lower-case letters, digits and `-` (or add `--package <name>`):

```powershell
New-Item -ItemType Directory D:\Trials\sap-product-feed; Set-Location D:\Trials\sap-product-feed
fcon new --template sap-product-feed
```

**4. Check it and run its tests.** The check passes with two warnings: a read by change time
can't see a record deleted in SAP.

```powershell
fcon check
fcon test
```

**5. Make the shop's database**, its user, its two tables and the Postgres package's record of
changes, in the checkout's Postgres. Choose your own password for `shop_feed`:

```powershell
$db = "$checkout\compose.yaml"
docker compose -f $db exec -T db psql -U feather -c "CREATE ROLE shop_feed LOGIN PASSWORD 'shop-feed-password'" -c "CREATE DATABASE shop"
Get-Content sql\tables.sql | docker compose -f $db exec -T db psql -U feather -d shop -v ON_ERROR_STOP=1
Get-Content "$checkout\packages\connectors\fcon-connector-postgres\src\fcon_connector_postgres\change_table.sql" | docker compose -f $db exec -T db psql -U feather -d shop -v ON_ERROR_STOP=1
docker compose -f $db exec -T db psql -U feather -d shop -c "GRANT SELECT, INSERT, UPDATE, DELETE ON products, prices, public.fcon_change TO shop_feed"
```

**6. Give your secrets.** Copy the example and put the database user's password in it:

```powershell
Copy-Item fcon.local.example.toml fcon.local.toml
notepad fcon.local.toml     # password = "shop-feed-password"
```

**7. Run the flows.** ERP 1's token address is plain http, so allow a sign-in there, in this
window only:

```powershell
$env:FCON_SIGN_IN_ALLOW_HTTP = "true"
fcon run products-feed
fcon run prices-feed
```

Each run says what it read and delivered: 5 products, then 7 prices.

**8. Look at the tables:**

```powershell
docker compose -f $db exec -T db psql -U feather -d shop -c "SELECT product, name, barcode FROM products ORDER BY 1" -c "SELECT product, sales_organization, distribution_channel, valid_from, valid_to, amount, currency FROM prices ORDER BY 1, 2, 4"
```

ERP 1's five products, FG-1001 "Espresso machine" with the barcode 8900000010011, and their
general prices: FG-1001 costs 349.00 rupees in 1000/10 until 31 December 2029, 369.00 from
1 January 2030, and 339.00 in 2000/10.

### Part 2: run it on a server

A server is Feather Connect's standard setup on one Linux machine with Docker,
`deploy/compose.yaml` (the database upgrade, the server, a worker and Caddy), started as
`docs/deploy.md` says. Below, the server is at `https://connect.example.com`; the commands marked
**server** run on that machine, in the checkout, the others on yours, in the project's folder.

**9. Let the worker reach ERP 1** (only for this trial). On the server, add to `deploy/.env`:

```
FCON_SIGN_IN_ALLOW_HTTP=true
```

then start the setup (`docker compose -f deploy/compose.yaml up -d --build`), start ERP 1 there
too, and join it to the setup's network, where the worker finds it at `http://simulator:8131`:

```sh
# server
docker compose -f simulator/compose.yaml up -d --build
docker network connect --alias simulator fcon_default fcon-simulator-simulator-1
```

The shop's database is any Postgres the worker can reach: from a container, the machine itself
is `host.docker.internal`. Make its user and tables there as in step 5.

**10. Make yourself an administrator and a token** (server). The token is printed once:

```sh
# server
docker compose -f deploy/compose.yaml exec server fcon users add admin
docker compose -f deploy/compose.yaml exec server fcon tokens add trial --user admin --role developer
```

Name the server and the token in your project's `fcon.local.toml`, never in `fcon.toml`:

```toml
[environments.trial]
url = "https://connect.example.com"
token = "fcon_..."
```

**11. Build the package file with its libraries, publish it and install it.** The local package
index (step 2) must be running: the build takes Feather Connect's packages from it and puts them,
with every other library, into the file, so the server needs no package index.

```powershell
fcon build --bundle
fcon publish dist\sap-product-feed-0.1.0.fcon --env trial --install
```

**12. Set the connections** (server). The switch in step 13 waits until they are set. The
dashboard's Connections page lists them only once the version is switched on, so set them with
the command line now (each secret is asked for; give the database user's password):

```sh
# server
c="docker compose -f deploy/compose.yaml exec server fcon connections"
$c set sap-erp read.base_url http://simulator:8131/systems/erp-1/ --reason "SAP product feed trial"
$c set sap-erp read.token_url http://simulator:8131/systems/erp-1/oauth/token --reason "SAP product feed trial"
$c set sap-erp read.client_id fcon-erp-1 --reason "SAP product feed trial"
$c set-secret sap-erp read.client-secret --reason "SAP product feed trial"   # any value: ERP 1 takes any
$c set shop-db write.host host.docker.internal --reason "SAP product feed trial"
$c set shop-db write.port 5442 --reason "SAP product feed trial"
$c set shop-db write.database shop --reason "SAP product feed trial"
$c set shop-db write.user shop_feed --reason "SAP product feed trial"
$c set shop-db write.tls_mode disable --reason "SAP product feed trial"
$c set-secret shop-db write.password --reason "SAP product feed trial"
```

**13. Switch the version on**, and see it live once a worker has started it:

```powershell
fcon switch sap-product-feed 0.1.0 --env trial --reason "first trial"
fcon packages --env trial
```

**14. Test the connections** in the dashboard: sign in at `https://connect.example.com`, open
Connections, then `sap-erp`, and test it: the read side signs in and both streams read a block.
From here on, its settings can be changed there too.

**15. Switch the flows on** (server). They are off until an operator switches them on; then each
runs every 15 minutes, the code's schedule:

```sh
# server
docker compose -f deploy/compose.yaml exec server fcon settings set sap-product-feed.products-feed on on --reason "SAP product feed trial"
docker compose -f deploy/compose.yaml exec server fcon settings set sap-product-feed.prices-feed on on --reason "SAP product feed trial"
```

To change the schedule, `... fcon settings set sap-product-feed.prices-feed schedule "every 1h"`;
`fcon settings clear` puts the code's back.

**16. Watch it.** The dashboard's Overview and Runs show each run, its tasks and its log;
`fcon runs --env trial` lists them on your machine. Within 15 minutes the shop's tables hold the
products and prices, as in step 8. Change a price on ERP 1's control page
(`http://127.0.0.1:8131/` on the server) and the next run brings it.

Installing, switching and switching flows on have no dashboard page yet (issue #173).
