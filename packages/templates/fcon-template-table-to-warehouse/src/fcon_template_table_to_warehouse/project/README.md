# Table to warehouse

A Feather Connect project started from the template `table-to-warehouse`: it reads a Postgres table
by what changed since the last read and keeps a copy of each row in a warehouse, a DuckDB file or a
MotherDuck database. It comes with a sample table of three orders to try it on. It is yours to
change: a later version of the template never changes it.

## What it does

| Flow | Reads | Sends to | Writes |
|---|---|---|---|
| `orders-to-warehouse` | the dataset `orders`: the shop's table `orders`, by what changed | the route `orders-to-duckdb` | the warehouse's table `orders`, by `order_id` |

- The flow runs every 15 minutes once switched on; an operator changes that on the server, and can
  clear it back to the code's.
- Each read asks the table for the rows whose `updated_at` is past the last one it saw, less 10
  minutes, so a row committed late is still read. A later run writes only what changed.
- A row deleted from the table stays in the warehouse: a read of what changed sees no deletes.
- To copy a table of your own, change the table, its key and its column of change times in
  `src/<your package>/flows.py`, and the warehouse's table in `sql/warehouse.sql`.

| Connection | Side | Signs in with |
|---|---|---|
| `shop-db` | read | the database user's password |
| `warehouse` | write | nothing for a file; an access token for MotherDuck |

## Files

```
pyproject.toml            the package; Feather Connect's packages from its package index
fcon.toml                 the contract of the flow library, in git
.env.example              copy it to .env (git-ignored): your own hub's address and token
src/table_to_warehouse/   the flow (flows.py)
tests/                    the tests, with simulated rows: fcon test
sql/sample.sql            Postgres: the sample table orders, with three orders
sql/warehouse.sql         DuckDB: the warehouse's table orders
```

## The trial, step by step

The steps are for PowerShell on Windows, with Docker Desktop running and a checkout of Feather
Connect. The shop's database is a database in the checkout's development Postgres (`docker compose
up -d` in the checkout, on `127.0.0.1:5442`); the warehouse is a DuckDB file in the project's folder.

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

**2. Copy the template** into an empty folder. The project is named after the folder, so name it
with lower-case letters, digits and `-` (or add `--package <name>`):

```powershell
New-Item -ItemType Directory D:\Trials\orders-warehouse; Set-Location D:\Trials\orders-warehouse
fcon new --template table-to-warehouse
```

**3. Check it and run its tests.** The check passes with two warnings: the warehouse's file is set
on your hub in step 7, and a read of what changed can't see a row deleted from the table.

```powershell
fcon check
fcon test
```

**4. Make the shop's database**, its user and the sample table, in the checkout's Postgres. Choose
your own password for `warehouse_feed`:

```powershell
$db = "$checkout\compose.yaml"
docker compose -f $db exec -T db psql -U feather -c "CREATE ROLE warehouse_feed LOGIN PASSWORD 'warehouse-feed-password'" -c "CREATE DATABASE shop"
Get-Content sql\sample.sql | docker compose -f $db exec -T db psql -U feather -d shop -v ON_ERROR_STOP=1
docker compose -f $db exec -T db psql -U feather -d shop -c "GRANT SELECT ON orders TO warehouse_feed"
```

**5. Make the warehouse:** the DuckDB file, with its table and the DuckDB package's record of changes:

```powershell
New-Item -ItemType Directory -Force $data
uv run --project $checkout python -c "import duckdb, sys; db = duckdb.connect(sys.argv[1]); [db.execute(open(each).read()) for each in sys.argv[2:]]" "$data\orders-warehouse.duckdb" sql\warehouse.sql "$checkout\packages\connectors\fcon-connector-duckdb\src\fcon_connector_duckdb\change_table.sql"
```

**6. Put it on your hub.** Put your token in `.env`; `fcon dev` builds the project, puts it on your
hub and runs a flow. This first try stops before the run: it names the settings and secrets the
connections still need.

```powershell
Copy-Item .env.example .env
notepad .env                # FCON_ENV_DEV_TOKEN=<your token>
fcon dev orders-to-warehouse
```

**7. Give your hub its connections, and run the flow.** Set them on your hub's **Connections** page,
or with these commands. The worker runs in Docker, so it finds the checkout's Postgres at `db:5432`
and the files of `$data` under `/data`:

```powershell
hub connections set shop-db read.host        db --reason trial
hub connections set shop-db read.port        5432 --reason trial
hub connections set shop-db read.database    shop --reason trial
hub connections set shop-db read.user        warehouse_feed --reason trial
hub connections set shop-db read.tls_mode    disable --reason trial
hub connections set warehouse write.database /data/orders-warehouse.duckdb --reason trial
"warehouse-feed-password" | hub connections set-secret shop-db read.password --reason trial
```

`/data` is the folder `FCON_HUB_DATA` names in the checkout's `.env`: put
`FCON_HUB_DATA=D:/Trials/hub-data` there, then start the hub again, in the checkout, with
`docker compose --profile hub up -d`. A connection belongs to the hub: another
project that names `warehouse` writes to the same file.

```powershell
fcon dev orders-to-warehouse
```

It says what it read and delivered: 3 orders.

**8. Look at what arrived** in the warehouse:

```powershell
uv run --project $checkout python -c "import duckdb, sys; print(duckdb.connect(sys.argv[1], read_only=True).sql('SELECT * FROM orders ORDER BY 1'))" "$data\orders-warehouse.duckdb"
```

The three sample orders, order 1001 of 369.00 among them.

**9. Change an order.** In the shop's database, `UPDATE orders SET total = 405.00, updated_at =
now() WHERE order_id = 1001`, then `fcon dev orders-to-warehouse` again: the warehouse has order 1001
at 405.00. The hub remembers what it read, so the second try
writes only that order.

### Part 2: run it on a server

The same as the guide of any Feather Connect package (`docs/deploy.md` in the checkout): build the
package file with its libraries (`fcon build --bundle`), hand `dist\orders-warehouse-0.1.0.fcon` to
the administrator, who publishes and installs it under **Packages**, then sets the connections under
**Connections**:

| Connection | Setting | Value |
|---|---|---|
| `shop-db` | `read.host`, `read.port`, `read.database`, `read.user` | the database: `db`, `5432`, `shop` and `warehouse_feed` for the checkout's Postgres |
| `shop-db` | `read.tls_mode` | `verify-full`, the default, for a database on another machine; `disable` only for a trial's local one |
| `shop-db` | secret `read.password` | the database user's password |
| `warehouse` | `write.database` | the DuckDB file's full path on the worker's machine (`docs/deploy.md`, "A DuckDB file"), or `md:<name>` |
| `warehouse` | secret `write.motherduck-token` | MotherDuck's access token, for `md:` only |

Then switch the version on, test the connections, and switch the flow on under **Flows**: it runs
every 15 minutes, the code's schedule.

Postgres and PostgreSQL are trademarks of the PostgreSQL Community Association of Canada. Feather
Connect is not affiliated with or endorsed by it.
