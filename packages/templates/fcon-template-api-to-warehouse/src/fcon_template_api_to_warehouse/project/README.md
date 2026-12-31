# API to warehouse

A Feather Connect project started from the template `api-to-warehouse`: it reads a list from a JSON
web API, a page at a time and by what changed since the last read, and keeps a copy of each record in
a warehouse, a DuckDB file or a MotherDuck database. Its example reads the materials of ERP 1, the
simulated ERP that comes with Feather Connect's checkout. It is yours to change: a later version of
the template never changes it.

## What it does

| Flow | Reads | Sends to | Writes |
|---|---|---|---|
| `materials-to-warehouse` | the dataset `materials`: the ERP's materials, by what changed | the route `materials-to-duckdb` | the warehouse's table `materials`, by `material` |

- The flow runs every 15 minutes once switched on; an operator changes that on the server, and can
  clear it back to the code's.
- Each read asks the API for what changed since the last change it saw, less 10 minutes, a page of
  200 at a time, so a change the API commits late is still read. A later run writes only what changed.
- The route turns the API's change time, a text, into a time for the warehouse.
- A record deleted in the API stays in the warehouse: a read of what changed sees no deletes.
- To read an API of your own, change the path, the key, how pages follow and how what changed is
  asked for in `src/<your package>/flows.py`, and the warehouse's table in `sql/warehouse.sql`.

| Connection | Side | Signs in with |
|---|---|---|
| `erp` | read | OAuth2 client details: a client id and secret |
| `warehouse` | write | nothing for a file; an access token for MotherDuck |

## Files

```
pyproject.toml            the package; Feather Connect's packages from its package index
fcon.toml                 the settings, in git: ERP 1's addresses, no secret
.env.example              copy it to .env (git-ignored): your own hub's address and token
src/api_to_warehouse/     the flow and the route's transform (flows.py)
tests/                    the tests, with simulated ERP records: fcon test
sql/warehouse.sql         DuckDB: the warehouse's table materials
```

## The trial, step by step

The steps are for PowerShell on Windows, with Docker Desktop running and a checkout of Feather
Connect. ERP 1 is the simulated ERP that comes with the checkout; the warehouse is a DuckDB file in
the project's folder.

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
docker compose -f "$checkout\simulator\compose.yaml" up --build    # ERP 1 on http://127.0.0.1:8131
```

**3. Copy the template** into an empty folder. The project is named after the folder, so name it
with lower-case letters, digits and `-` (or add `--package <name>`):

```powershell
New-Item -ItemType Directory D:\Trials\materials-warehouse; Set-Location D:\Trials\materials-warehouse
fcon new --template api-to-warehouse
```

**4. Check it and run its tests.** The check passes with two warnings: the warehouse's file is set
on your hub in step 7, and a read of what changed can't see a record deleted in the API.

```powershell
fcon check
fcon test
```

**5. Make the warehouse:** the DuckDB file, with its table and the DuckDB package's record of changes:

```powershell
New-Item -ItemType Directory -Force $data
uv run --project $checkout python -c "import duckdb, sys; db = duckdb.connect(sys.argv[1]); [db.execute(open(each).read()) for each in sys.argv[2:]]" "$data\materials-warehouse.duckdb" sql\warehouse.sql "$checkout\packages\connectors\fcon-connector-duckdb\src\fcon_connector_duckdb\change_table.sql"
```

**6. Put it on your hub.** Put your token in `.env`; `fcon dev` builds the project, puts it on your
hub and runs a flow. This first try stops before the run: it names the settings and secrets the
connections still need.

```powershell
Copy-Item .env.example .env
notepad .env                # FCON_ENV_DEV_TOKEN=<your token>
fcon dev materials-to-warehouse
```

**7. Give your hub its connections, and run the flow.** Set them on your hub's **Connections** page,
or with these commands. The worker runs in Docker, so it finds the simulator at
`host.docker.internal` and the files of `$data` under `/data`:

```powershell
hub connections set erp read.sign_in         client_details --reason trial
hub connections set erp read.base_url        http://host.docker.internal:8131/systems/erp-1/ --reason trial
hub connections set erp read.token_url       http://host.docker.internal:8131/systems/erp-1/oauth/token --reason trial
hub connections set erp read.client_id       fcon-erp-1 --reason trial
hub connections set warehouse write.database /data/materials-warehouse.duckdb --reason trial
"erp-1-client-secret" | hub connections set-secret erp read.client-secret --reason trial
```

`/data` is the folder `FCON_HUB_DATA` names in the checkout's `.env`: put
`FCON_HUB_DATA=D:/Trials/hub-data` there, then start the hub again, in the checkout, with
`docker compose --profile hub up -d`. A connection belongs to the hub: another
project that names `warehouse` writes to the same file.

```powershell
fcon dev materials-to-warehouse
```

It says what it read and delivered: 5 materials.

**8. Look at what arrived** in the warehouse:

```powershell
uv run --project $checkout python -c "import duckdb, sys; print(duckdb.connect(sys.argv[1], read_only=True).sql('SELECT * FROM materials ORDER BY 1'))" "$data\materials-warehouse.duckdb"
```

ERP 1's five materials, `TEA-001` "Masala tea" among them.

**9. Change a material.** On the simulator's control page, `http://127.0.0.1:8131/`, rename ERP 1's
`TEA-001` to "Masala chai", then run `fcon dev materials-to-warehouse` again: the warehouse has the
new name. The hub remembers what it read, so the second try writes only that material.

### Part 2: run it on a server

The same as the guide of any Feather Connect package (`docs/deploy.md` in the checkout): build the
package file with its libraries (`fcon build --bundle`), hand `dist\materials-warehouse-0.1.0.fcon`
to the administrator, who publishes and installs it under **Packages**, then sets the connections
under **Connections**:

| Connection | Setting | Value |
|---|---|---|
| `erp` | `read.sign_in` | `client_details` |
| `erp` | `read.base_url` | the ERP's address, such as `http://simulator:8131/systems/erp-1/` |
| `erp` | `read.token_url` | its token address, such as `http://simulator:8131/systems/erp-1/oauth/token` |
| `erp` | `read.client_id`, secret `read.client-secret` | the client's details |
| `warehouse` | `write.database` | the DuckDB file's full path on the worker's machine (`docs/deploy.md`, "A DuckDB file"), or `md:<name>` |
| `warehouse` | secret `write.motherduck-token` | MotherDuck's access token, for `md:` only |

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
flow on under **Flows**: it runs every 15 minutes, the code's schedule.
