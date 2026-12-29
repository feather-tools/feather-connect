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
  settings; a local run (`fcon run`) shows the hold as a warning and posts nothing.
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
fcon.toml                 the settings, in git: POS 1's, ERP 1's and a local Postgres's addresses, no secret
fcon.local.example.toml   copy it to fcon.local.toml (git-ignored): the report's file, the secrets and your own values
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

### Part 1: run it on your machine

**1. Name the checkout, and the `fcon` command.** In every new PowerShell window:

```powershell
$checkout = "D:\path\to\feather-connect"                  # your checkout
function fcon { uv run --project $checkout fcon @args }    # Feather Connect's own fcon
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

**4. Check it and run its tests.** The check passes with two warnings: the sales report's file
has no path yet (step 6 gives it), and a read of what changed can't see a bill deleted at the POS.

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
uv run --project $checkout python -c "import duckdb, sys; db = duckdb.connect(sys.argv[1]); [db.execute(open(each).read()) for each in sys.argv[2:]]" "$PWD\sales-report.duckdb" sql\report.sql "$checkout\packages\connectors\fcon-connector-duckdb\src\fcon_connector_duckdb\change_table.sql"
```

**6. Give your settings and secrets.** Copy the example; put the report file's full path and the
database user's password in it:

```powershell
Copy-Item fcon.local.example.toml fcon.local.toml
notepad fcon.local.toml     # database = "D:/Trials/shop-sales/sales-report.duckdb", password = "shop-feed-password"
```

**7. Run the flow.** The simulator's token addresses are plain http, so allow a sign-in there, in
this window only:

```powershell
$env:FCON_SIGN_IN_ALLOW_HTTP = "true"
fcon run sales-posting
```

It says what it read and delivered: POS 1's 5 bills, to each of the three routes.

**8. Look at what arrived.** ERP 1's control page, `http://127.0.0.1:8131/`, lists the 5 sales. In
the shop's database and in the report:

```powershell
docker compose -f $db exec -T db psql -U feather -d shop -c "SELECT bill, line, material, quantity, price, amount FROM bill_lines ORDER BY 1, 2"
uv run --project $checkout python -c "import duckdb, sys; print(duckdb.connect(sys.argv[1], read_only=True).sql('SELECT * FROM sales_by_material'))" "$PWD\sales-report.duckdb"
```

**9. Ring up a bill, and check its price.** On the control page, add the bill `B-0006` at POS 1
with one line, 3 `TEA-001` at 135.00, and run `fcon run sales-posting` again: `B-0006` reaches
the ERP and both databases. Every local run is a first run, so it sends the other bills again too;
on a server, a later run sends only what changed. With the ERP's prices in the same database (run
the template `erp-materials-to-pos`'s `prices-feed` first), the price check lists its line, 135.00
against the ERP's 120.00:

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
| `shop-db` | `write.host`, `write.port`, `write.database`, `write.user`, `write.tls_mode` | the database, as in fcon.toml |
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
