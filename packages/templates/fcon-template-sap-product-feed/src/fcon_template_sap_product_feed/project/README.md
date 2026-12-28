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
running. The index serves Feather Connect's packages, as the SAP connector is on no public one (issue
#243); it builds them first, which takes a minute.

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
`docs/deploy.md` says. Below, the server is at `https://connect.example.com`.

Who does what: the developer builds the package file on their machine (step 11) and hands it to
the administrator, who does everything on the server. A developer needs no access to it. Most
steps are on the dashboard; each says the `fcon` command that does the same. The commands marked
**server** run on that machine, in the checkout; they are the steps no dashboard page does.

**9. Let the worker reach ERP 1** (only for this trial; server). Add to `deploy/.env`:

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

**10. The first administrator.** The first administrator is made on
the server; there is no page for it, since nobody can sign in yet. The command asks for a password:

```sh
# server
docker compose -f deploy/compose.yaml exec server fcon users add admin
```

Sign in at `https://connect.example.com` as `admin`. Others are added under **Administration**,
**Users**; a developer needs no user here, and on a team's test server gets the role **operator**. A
lost password is reset there too, or with `fcon users reset-password <name>` on the server.

The commands below that end in `--env trial` do from a terminal what the pages do. They need the
server's address and an operator's token, made under **Administration**, **API tokens**:

```powershell
$env:FCON_ENV_TRIAL_URL = "https://connect.example.com"
$env:FCON_ENV_TRIAL_TOKEN = "fcon_..."
```

**11. Build the package file with its libraries** (the developer, on their machine). The local
package index (step 2) must be running: the build takes Feather Connect's packages from it and
puts them, with every other library, into the file, so the server needs no package index.

```powershell
fcon build --bundle
```

Hand `dist\sap-product-feed-0.1.0.fcon` to the administrator.

**12. Publish it** (the administrator). Open **Packages** and press **Publish a package**. Choose
`sap-product-feed-0.1.0.fcon` and press **Publish**. The package's page says that `0.1.0` is
published. Ticking **Install it now** does step 13 too. (The same:
`fcon publish sap-product-feed-0.1.0.fcon --env trial`, with `--install` for both.)

**13. Install it.** Open **Packages**, then `sap-product-feed`: the version `0.1.0` is
*published*. Press **Install** in its row. The page says "Installing sap-product-feed 0.1.0" and
refreshes itself until a worker has installed it, a minute or two. (The same:
`fcon install sap-product-feed 0.1.0 --env trial`, with an operator's token not limited to publishing.)

**14. Set the connections.** The switch in step 15 waits until they are set. Open
**Connections**: `sap-erp` and `shop-db` are listed, from the version installed. On each
connection's page, press **Edit** beside a setting, type the value and a reason
("SAP product feed trial"), and **Save**; a secret has **Set** in the Secrets table:

| Connection | Setting | Value |
|---|---|---|
| `sap-erp` | `read.base_url` | `http://simulator:8131/systems/erp-1/` |
| `sap-erp` | `read.token_url` | `http://simulator:8131/systems/erp-1/oauth/token` |
| `sap-erp` | `read.client_id` | `fcon-erp-1` |
| `sap-erp` | secret `read.client-secret` | any value: ERP 1 takes any |
| `shop-db` | `write.host` | `host.docker.internal` |
| `shop-db` | `write.port` | `5442` |
| `shop-db` | `write.database` | `shop` |
| `shop-db` | `write.user` | `shop_feed` |
| `shop-db` | `write.tls_mode` | `disable` |
| `shop-db` | secret `write.password` | the database user's password |

(The same on the server: `fcon connections set sap-erp read.base_url <value> --reason "..."`,
and `fcon connections set-secret sap-erp read.client-secret --reason "..."`, which asks for it.)

**15. Switch the version on.** Back on the package's page, the version's row has **Switch to
0.1.0**. It opens a page that lists the flows it brings, `products-feed` and `prices-feed`; give
a reason if it asks, and press **Switch to 0.1.0**. A connection still missing a value is named
there, with a link to it. The package's page shows the switch until a worker has started the
version; then **Switched on** reads `0.1.0`. (The same: `fcon switch sap-product-feed 0.1.0 --env
trial --reason "first trial"`, and `fcon packages --env trial`.)

**16. Test the connections.** Open **Connections**, then `sap-erp`, and press **Test
connection**: the read side signs in and both streams read a block. Do the same for `shop-db`.

**17. Switch the flows on.** They are off until an operator switches them on. Open **Flows**: each
flow's row has **Switch on**. Once on, each runs every 15 minutes, the code's schedule. To change
it, open the flow, press **Edit** beside `schedule`, type `every 1h` and **Save**; **Use the
code's value for schedule** puts the code's back. (The same on the server: `fcon settings set
sap-product-feed.prices-feed on on --reason "..."`, `... schedule "every 1h"`, and `fcon settings
clear`.)

**18. Watch it.** On the dashboard:

- **Overview** shows today's records and what needs a look; its tabs have the flow picture
  (**Flow picture**), the counts of a day (**Record counts**), why a flow waits (**Readiness**) and
  the call budgets (**Budgets**).
- **Runs** shows each run, its tasks and its log (`fcon runs --env trial`).
- **Routes** shows `products-to-postgres` and `prices-to-postgres`: their deliveries, what failed
  and why, the records the database refused (**Set aside**), what waits for approval (**What
  waits**), and each route's settings.
- **Data** shows what the hub keeps of `products` and `prices`: each slice's versions, two versions
  compared, and one record followed by its key to the routes that sent it.
- **Holds** shows the changes waiting for an approver, if a route's settings hold some. Deciding
  them needs an operator or above with the right to approve, given under **Administration**,
  **Users**.

The search box at the top of every page finds a flow, dataset, route or connection by its name,
and a record by its key. Within 15 minutes the shop's tables hold the products and prices, as in
step 8. Change a price on ERP 1's control page (`http://127.0.0.1:8131/` on the server) and the
next run brings it.
