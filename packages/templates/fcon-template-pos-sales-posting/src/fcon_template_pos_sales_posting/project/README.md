# POS sales posting

A Feather Connect project started from the template `pos-sales-posting`: it reads a point of
sale's (POS) bills, each with its lines, over its JSON web API, once, and sends them along three
routes, each with its own mapping: to the ERP as sales; into a Postgres database, as bills with a
view of their lines; and into a DuckDB file (or MotherDuck), with a report of what sold. A sale of
more than 10,000 waits for an approver before it reaches the ERP. With the ERP's prices in the
same Postgres database, from the template `erp-materials-to-pos`, a price check lists every sale
line charged at a price other than the ERP's current one. It is yours to change: a later version
of the template never changes it.

## What it does

The flow `sales-posting` reads the dataset `bills`, the POS's bills by what changed, and sends
each bill to:

| Route | Writes | Mapping |
|---|---|---|
| `sales-to-erp` | `PUT /api/sales/{bill}` at the ERP | the bill, its lines without their names (`sale`) |
| `bills-to-postgres` | the table `bills` of the shop's database, by `bill` | one row, the lines as JSON (`bill_row`) |
| `bills-to-duckdb` | the table `bills` of the sales report, by `bill` | the same row |

- The flow runs every 5 minutes once switched on; an operator changes that on the server, and can
  clear it back to the code's.
- Each read asks the POS for what changed since the last change it saw, less 10 minutes, a page of
  200 at a time. A later run sends only the bills that changed; a line changed at the POS changes
  its bill.
- **A large sale waits.** The route `sales-to-erp` has the approval rule `large-sale`,
  `total > 10000`: such a sale is posted only once an approver approves it, under **Holds** on the
  server. The bill reaches both databases at once. An operator can change the rule on the route's
  settings; `fcon dev` shows the hold as a warning.
- One route failing holds back only that route: the ERP down, the bills still reach both databases.
- A bill deleted at the POS stays posted: a read of what changed sees no deletes.

| Connection | Side | Signs in with |
|---|---|---|
| `pos` | read | OAuth2 refresh token: a client id and secret, and the refresh token |
| `erp` | write | OAuth2 client details: a client id and secret |
| `shop-db` | write | the database user's password |
| `sales-report` | write | nothing for a file; an access token for MotherDuck |

### The price check

`sql/price_check.sql` is a query you run in the shop's database when you like. It lists each sale
line whose price differs from the ERP's price for its material, beside that price. Two things to
know:

- It needs the ERP's prices in the same database: the table `prices`, which a project started from
  the template `erp-materials-to-pos` writes. Without it the query fails, naming the table.
- It compares with the ERP's price **now**, not the price on the day of the sale: after a price
  change, every earlier line sold at the old price is listed too.

## Files

```
pyproject.toml            the package; Feather Connect's packages from its package index
fcon.toml                 the contract of the flow library, in git
.env.example              copy it to .env (git-ignored): your own hub's address and token
src/pos_sales_posting/    the flow, the approval rule and the routes' mappings (flows.py)
tests/                    the tests, with simulated POS bills: fcon test
sql/tables.sql            Postgres: the table bills and the view bill_lines
sql/report.sql            DuckDB: the table bills and the view sales_by_material
sql/price_check.sql       Postgres: the price check
```

## The trial, step by step

The steps are for PowerShell on Windows, with Docker Desktop running and a checkout of Feather
Connect. POS 1 and ERP 1 are the simulated POS and ERP that come with the checkout; the shop's
database is a database in the checkout's development Postgres (`docker compose up -d` in the
checkout, on `127.0.0.1:5442`); the sales report is a DuckDB file in the project's folder.

### Part 1: run it on your own hub

Your own hub is a server and a worker on this machine, `http://127.0.0.1:8088`. If you have none yet,
start one and make its token: `docs/project-commands.md` in the checkout, "Your own hub".

**1. Name the checkout, the `fcon` command, and your hub's own.** In every new PowerShell window:

```powershell
$checkout = "D:\path\to\feather-connect"                  # your checkout
$data = "D:\Trials\hub-data"                              # the files your hub reads and writes
function fcon { uv run --project $checkout fcon @args }    # Feather Connect's own fcon
function hub { $input | docker compose -f "$checkout\compose.yaml" --profile hub exec -T hub-server fcon @args }    # fcon on your hub
```

**2. Start the simulator** in a window of its own, and leave it running:

```powershell
docker compose -f "$checkout\simulator\compose.yaml" up --build    # POS 1 and ERP 1 on http://127.0.0.1:8131
```

**3. Copy the template** into an empty folder. The project is named after the folder, so name it
with lower-case letters, digits and `-` (or add `--package <name>`):

```powershell
New-Item -ItemType Directory D:\Trials\shop-sales; Set-Location D:\Trials\shop-sales
fcon new --template pos-sales-posting
```

**4. Check it and run its tests.** The check passes with two warnings: the sales report's file has
no path yet (it is set on your hub in step 7), and a read of what changed can't see a bill deleted
at the POS.

```powershell
fcon check
fcon test
```

**5. Make the shop's database and the sales report.** In the checkout's Postgres, the database
`shop`, its user, the table `bills` and the Postgres package's record of changes (skip the first
command if the template `erp-materials-to-pos` made them already); choose your own password for
`shop_feed`. Then the DuckDB file with its table and the DuckDB package's record of changes:

```powershell
$db = "$checkout\compose.yaml"
docker compose -f $db exec -T db psql -U feather -c "CREATE ROLE shop_feed LOGIN PASSWORD 'shop-feed-password'" -c "CREATE DATABASE shop"
Get-Content sql\tables.sql | docker compose -f $db exec -T db psql -U feather -d shop -v ON_ERROR_STOP=1
Get-Content "$checkout\packages\connectors\fcon-connector-postgres\src\fcon_connector_postgres\change_table.sql" | docker compose -f $db exec -T db psql -U feather -d shop -v ON_ERROR_STOP=1
docker compose -f $db exec -T db psql -U feather -d shop -c "GRANT SELECT, INSERT, UPDATE, DELETE ON bills, public.fcon_change TO shop_feed" -c "GRANT SELECT ON bill_lines TO shop_feed"
New-Item -ItemType Directory -Force $data
uv run --project $checkout python -c "import duckdb, sys; db = duckdb.connect(sys.argv[1]); [db.execute(open(each).read()) for each in sys.argv[2:]]" "$data\shop-sales.duckdb" sql\report.sql "$checkout\packages\connectors\fcon-connector-duckdb\src\fcon_connector_duckdb\change_table.sql"
```

**6. Put it on your hub.** Put your token in `.env`; `fcon dev` builds the project, puts it on your
hub and runs a flow. This first try stops before the run: it names the settings and secrets the
connections still need.

```powershell
Copy-Item .env.example .env
notepad .env                # FCON_ENV_DEV_TOKEN=<your token>
fcon dev sales-posting
```

**7. Give your hub its connections, and run the flow.** Set them on your hub's **Connections** page,
or with these commands. The worker runs in Docker, so it finds the simulator at
`host.docker.internal`, the checkout's Postgres at `db:5432` and the files of `$data` under `/data`:

```powershell
hub connections set pos read.sign_in            refresh_token --reason trial
hub connections set pos read.base_url           http://host.docker.internal:8131/systems/pos-1/ --reason trial
hub connections set pos read.token_url          http://host.docker.internal:8131/systems/pos-1/oauth/token --reason trial
hub connections set pos read.client_id          fcon-pos-1 --reason trial
hub connections set erp write.sign_in           client_details --reason trial
hub connections set erp write.base_url          http://host.docker.internal:8131/systems/erp-1/ --reason trial
hub connections set erp write.token_url         http://host.docker.internal:8131/systems/erp-1/oauth/token --reason trial
hub connections set erp write.client_id         fcon-erp-1 --reason trial
hub connections set shop-db write.host          db --reason trial
hub connections set shop-db write.port          5432 --reason trial
hub connections set shop-db write.database      shop --reason trial
hub connections set shop-db write.user          shop_feed --reason trial
hub connections set shop-db write.tls_mode      disable --reason trial
hub connections set sales-report write.database /data/shop-sales.duckdb --reason trial
"pos-1-client-secret" | hub connections set-secret pos read.client-secret --reason trial
"pos-1-refresh-token-2" | hub connections set-secret pos read.refresh-token --reason trial
"erp-1-client-secret" | hub connections set-secret erp write.client-secret --reason trial
"shop-feed-password" | hub connections set-secret shop-db write.password --reason trial
```

`/data` is the folder `FCON_HUB_DATA` names in the checkout's `.env`: put
`FCON_HUB_DATA=D:/Trials/hub-data` there, then start the hub again, in the checkout, with
`docker compose --profile hub up -d`.

```powershell
fcon dev sales-posting
```

It says what it read and delivered: POS 1's 5 bills, to each of the three routes.

**8. Look at what arrived.** ERP 1's control page, `http://127.0.0.1:8131/`, lists the 5 sales. In
the shop's database and in the report:

```powershell
docker compose -f $db exec -T db psql -U feather -d shop -c "SELECT bill, line, material, quantity, price, amount FROM bill_lines ORDER BY 1, 2"
uv run --project $checkout python -c "import duckdb, sys; print(duckdb.connect(sys.argv[1], read_only=True).sql('SELECT * FROM sales_by_material'))" "$data\shop-sales.duckdb"
```

**9. Ring up a bill, and check its price.** On the control page, add the bill `B-0006` at POS 1 with
one line, 3 `TEA-001` at 135.00, and run `fcon dev sales-posting` again: `B-0006` reaches the ERP
and both databases. The hub remembers what it read, so the second try sends only that bill. With the
ERP's prices in the same database (run the template `erp-materials-to-pos`'s `prices-feed` first),
the price check lists its line, 135.00 against the ERP's 120.00:

```powershell
Get-Content sql\price_check.sql | docker compose -f $db exec -T db psql -U feather -d shop
```

A bill over 10,000, such as 30 `FG-1001` at 349.00, reaches both databases but not the ERP: the
run warns that it waits for approval.

### Part 2: run it on a server

The same as the guide of any Feather Connect package (`docs/deploy.md` in the checkout): build the
package file with its libraries (`fcon build --bundle`), hand `dist\shop-sales-0.1.0.fcon` to the
administrator, who publishes and installs it under **Packages**, then sets the connections under
**Connections**:

| Connection | Setting | Value |
|---|---|---|
| `pos` | `read.sign_in` | `refresh_token` |
| `pos` | `read.base_url` | the POS's address, such as `http://simulator:8131/systems/pos-1/` |
| `pos` | `read.token_url` | its token address, such as `http://simulator:8131/systems/pos-1/oauth/token` |
| `pos` | `read.client_id`, secrets `read.client-secret` and `read.refresh-token` | the client's details and the refresh token |
| `erp` | `write.sign_in` | `client_details` |
| `erp` | `write.base_url` | the ERP's address, such as `http://simulator:8131/systems/erp-1/` |
| `erp` | `write.token_url` | its token address, such as `http://simulator:8131/systems/erp-1/oauth/token` |
| `erp` | `write.client_id`, secret `write.client-secret` | the client's details |
| `shop-db` | `write.host`, `write.port`, `write.database`, `write.user`, `write.tls_mode` | the database: `db`, `5432`, `shop`, `shop_feed` and `disable` for the checkout's Postgres |
| `shop-db` | secret `write.password` | the database user's password |
| `sales-report` | `write.database` | the DuckDB file's full path on the worker's machine (`docs/deploy.md`, "A DuckDB file"), or `md:<name>` |
| `sales-report` | secret `write.motherduck-token` | MotherDuck's access token, for `md:` only |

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
flow on under **Flows**: it runs every 5 minutes, the code's schedule. A large sale waits under
**Holds** until an operator with the right to approve approves it; the next run posts it.
