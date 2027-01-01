# ERP materials to POS

A Feather Connect project started from the template `erp-materials-to-pos`: it reads an ERP's
materials and their prices over its JSON web API, each once, and sends them along two routes: to
the point of sale (POS), as its items and prices, so the tills sell at the ERP's price; and into a
Postgres database, so the prices the tills charged can be checked against the ERP's (the template
`pos-sales-posting` has the check). It is yours to change: a later version of the template never
changes it.

## What it does

| Flow | Reads | Sends to | Writes |
|---|---|---|---|
| `materials-feed` | the dataset `materials`: the ERP's materials, by what changed | the route `materials-to-pos` | `PUT /api/items/{material}` at the POS |
| | | the route `materials-to-postgres` | the table `materials`, by `material` |
| `prices-feed` | the dataset `prices`: the ERP's prices, by what changed | the route `prices-to-pos` | `PUT /api/prices/{material}` at the POS |
| | | the route `prices-to-postgres` | the table `prices`, by `material` |

- Both flows run every 15 minutes once switched on; an operator changes that on the server, and
  can clear it back to the code's.
- Each read asks the ERP for what changed since the last change it saw, less 10 minutes, a page of
  200 at a time, so a change the ERP commits late is still read. A later run sends the POS and the
  database only what changed.
- The hub keeps each material and price once; each route takes what it needs: the POS gets the
  amount as the ERP gives it ("120.00"), the database a decimal.
- The view `material_prices` shows each material beside its current price.
- A material or price deleted in the ERP stays at the POS and in the database: a read of what
  changed sees no deletes.

| Connection | Side | Signs in with |
|---|---|---|
| `erp` | read | OAuth2 client details: a client id and secret |
| `pos` | write | OAuth2 refresh token: a client id and secret, and the refresh token |
| `shop-db` | write | the database user's password |

## Files

```
pyproject.toml            the package; Feather Connect's packages from its package index
fcon.toml                 the contract of the flow library, in git
.env.example              copy it to .env (git-ignored): your own hub's address and token
src/erp_materials_to_pos/ the flows and the routes' transforms (flows.py)
tests/                    the tests, with simulated ERP records: fcon test
sql/tables.sql            the tables materials and prices, and the view material_prices
```

## The trial, step by step

The steps are for PowerShell on Windows, with Docker Desktop running and a checkout of Feather
Connect. ERP 1 and POS 1 are the simulated ERP and POS that come with the checkout; the shop's
database is a database in the checkout's development Postgres (`docker compose up -d` in the
checkout, on `127.0.0.1:5442`).

### Part 1: run it on your own hub

Your own hub is a server and a worker on this machine, `http://127.0.0.1:8088`. If you have none yet,
start one and make its token: `docs/project-commands.md` in the checkout, "Your own hub".

**1. Name the checkout, the `fcon` command, and your hub's own.** In every new PowerShell window:

```powershell
$checkout = "D:\path\to\feather-connect"                  # your checkout
function fcon { uv run --project $checkout fcon @args }    # Feather Connect's own fcon
function hub { $input | docker compose -f "$checkout\compose.yaml" --profile hub exec -T hub-server fcon @args }    # fcon on your hub
```

**2. Start the simulator** in a window of its own, and leave it running:

```powershell
docker compose -f "$checkout\simulator\compose.yaml" up --build    # ERP 1 and POS 1 on http://127.0.0.1:8131
```

**3. Copy the template** into an empty folder. The project is named after the folder, so name it
with lower-case letters, digits and `-` (or add `--package <name>`):

```powershell
New-Item -ItemType Directory D:\Trials\shop-feed; Set-Location D:\Trials\shop-feed
fcon new --template erp-materials-to-pos
```

**4. Check it and run its tests.** The check passes with warnings: a read of what changed can't
see a record deleted in the ERP.

```powershell
fcon check
fcon test
```

**5. Make the shop's database**, its user, its tables and the Postgres package's record of
changes, in the checkout's Postgres. Choose your own password for `shop_feed`:

```powershell
$db = "$checkout\compose.yaml"
docker compose -f $db exec -T db psql -U feather -c "CREATE ROLE shop_feed LOGIN PASSWORD 'shop-feed-password'" -c "CREATE DATABASE shop"
Get-Content sql\tables.sql | docker compose -f $db exec -T db psql -U feather -d shop -v ON_ERROR_STOP=1
Get-Content "$checkout\packages\connectors\fcon-connector-postgres\src\fcon_connector_postgres\change_table.sql" | docker compose -f $db exec -T db psql -U feather -d shop -v ON_ERROR_STOP=1
docker compose -f $db exec -T db psql -U feather -d shop -c "GRANT SELECT, INSERT, UPDATE, DELETE ON materials, prices, public.fcon_change TO shop_feed" -c "GRANT SELECT ON material_prices TO shop_feed"
```

**6. Put it on your hub.** Put your token in `.env`; `fcon dev` builds the project, puts it on your
hub and runs a flow. This first try stops before the run: it names the settings and secrets the
connections still need.

```powershell
Copy-Item .env.example .env
notepad .env                # FCON_ENV_DEV_TOKEN=<your token>
fcon dev materials-feed
```

**7. Give your hub its connections, and run the flows.** Set them on your hub's **Connections**
page, or with these commands. The worker runs in Docker, so it finds the simulator at
`host.docker.internal` and the checkout's Postgres at `db:5432`:

```powershell
hub connections set erp read.sign_in       client_details --reason trial
hub connections set erp read.base_url      http://host.docker.internal:8131/systems/erp-1/ --reason trial
hub connections set erp read.token_url     http://host.docker.internal:8131/systems/erp-1/oauth/token --reason trial
hub connections set erp read.client_id     fcon-erp-1 --reason trial
hub connections set pos write.sign_in      refresh_token --reason trial
hub connections set pos write.base_url     http://host.docker.internal:8131/systems/pos-1/ --reason trial
hub connections set pos write.token_url    http://host.docker.internal:8131/systems/pos-1/oauth/token --reason trial
hub connections set pos write.client_id    fcon-pos-1 --reason trial
hub connections set shop-db write.host     db --reason trial
hub connections set shop-db write.port     5432 --reason trial
hub connections set shop-db write.database shop --reason trial
hub connections set shop-db write.user     shop_feed --reason trial
hub connections set shop-db write.tls_mode disable --reason trial
"erp-1-client-secret" | hub connections set-secret erp read.client-secret --reason trial
"pos-1-client-secret" | hub connections set-secret pos write.client-secret --reason trial
"pos-1-refresh-token" | hub connections set-secret pos write.refresh-token --reason trial
"shop-feed-password" | hub connections set-secret shop-db write.password --reason trial
```

```powershell
fcon dev materials-feed
fcon dev prices-feed
```

Each run says what it read and delivered: 5 materials, then 5 prices, to each of its two routes.

**8. Look at what arrived.** In the database:

```powershell
docker compose -f $db exec -T db psql -U feather -d shop -c "SELECT * FROM material_prices ORDER BY 1"
```

ERP 1's five materials, `TEA-001` "Masala tea" at 120.00 rupees among them. POS 1's control page,
`http://127.0.0.1:8131/`, lists the same items and prices.

**9. Change a price.** On the control page, change ERP 1's price of `TEA-001` to 135.00, then run
`fcon dev prices-feed` again: the POS and the database have `TEA-001` at 135.00. The hub
remembers what it read, so the second try sends only that price.

### Part 2: run it on a server

The same as the guide of any Feather Connect package (`docs/deploy.md` in the checkout): build the
package file with its libraries (`fcon build --bundle`), hand `dist\shop-feed-0.1.0.fcon` to the
administrator, who publishes and installs it under **Packages**, then sets the connections under
**Connections**:

| Connection | Setting | Value |
|---|---|---|
| `erp` | `read.sign_in` | `client_details` |
| `erp` | `read.base_url` | the ERP's address, such as `http://simulator:8131/systems/erp-1/` |
| `erp` | `read.token_url` | its token address, such as `http://simulator:8131/systems/erp-1/oauth/token` |
| `erp` | `read.client_id`, secret `read.client-secret` | the client's details |
| `pos` | `write.sign_in` | `refresh_token` |
| `pos` | `write.base_url` | the POS's address, such as `http://simulator:8131/systems/pos-1/` |
| `pos` | `write.token_url` | its token address, such as `http://simulator:8131/systems/pos-1/oauth/token` |
| `pos` | `write.client_id`, secrets `write.client-secret` and `write.refresh-token` | the client's details and the refresh token |
| `shop-db` | `write.host`, `write.port`, `write.database`, `write.user`, `write.tls_mode` | the database: `db`, `5432`, `shop`, `shop_feed` and `disable` for the checkout's Postgres |
| `shop-db` | secret `write.password` | the database user's password |

A trial on the simulator signs in over plain http, which the server and the worker must both
allow, for a trial only: `FCON_SIGN_IN_ALLOW_HTTP=true` in `deploy/.env` reaches the worker, and a
file beside `compose.yaml`, such as `compose.http.yaml`, gives it to the server, so the connection's
page takes the simulator's addresses (name both files in every `docker compose` command):

```yaml
services:
  server:
    environment:
      FCON_SIGN_IN_ALLOW_HTTP: "true"
```
 Then switch the version on, test the connections, and switch the
flows on under **Flows**: each runs every 15 minutes, the code's schedule.
