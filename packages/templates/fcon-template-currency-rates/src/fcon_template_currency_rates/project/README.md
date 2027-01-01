# Currency rates

A Feather Connect project started from the template `currency-rates`: it reads daily currency rates from
[Frankfurter](https://frankfurter.dev/), a free public web API that needs no key, and keeps each rate
in a Postgres table. Its data is live: a new day brings new rates, and now and then an earlier one is
corrected. It is yours to change: a later version of the template never changes it.

## What it does

| Flow | Reads | Sends to | Writes |
|---|---|---|---|
| `rates-to-postgres` | the dataset `rates`: what 1 US dollar is worth in INR, EUR, GBP, AED and JPY, by day | the route `rates-to-table` | the table `currency_rate`, by `rate_id` |

- The flow runs every 6 hours once switched on; an operator changes that on the server, and can
  clear it back to the code's.
- The first read asks for every day since 1 December 2026. Each later one asks only from 7 days before the
  newest day it saw, so a rate corrected after its day is still found. A later run writes only what
  is new or changed.
- No field of the API's own names a rate, so the flow adds one, `rate_id`, such as `USD-INR-2026-12-30`.
- The route makes the day a date and the rate an exact number.
- To follow other currencies or days, change `BASE`, `QUOTES` and `FIRST_DAY` in
  `src/<your package>/flows.py`. The next read then asks for everything again.

| Connection | Side | Signs in with |
|---|---|---|
| `rates-api` | read | nothing |
| `rates-db` | write | the database user's password |

## Files

```
pyproject.toml            the package; Feather Connect's packages from its package index
fcon.toml                 the contract of the flow library, in git
.env.example              copy it to .env (git-ignored): your own hub's address and token
src/currency_rates/       the flow, the rates' ids and the route's transform (flows.py)
tests/                    the tests, with made-up rates: fcon test
sql/tables.sql            Postgres: the table currency_rate
```

## The trial, step by step

The steps are for PowerShell on Windows, with Docker Desktop running and a checkout of Feather
Connect; [on Linux and macOS](#part-1-on-linux-and-macos), the same commands follow them. The
database is one of its own in the checkout's development Postgres.

### Part 1: run it on your own hub

Your own hub is a server and a worker on this machine, `http://127.0.0.1:8088`. If you have none yet,
start one and make its token: `docs/project-commands.md` in the checkout, "Your own hub".

**1. Name the checkout, the `fcon` command, and your hub's own.** In every new PowerShell window:

```powershell
$checkout = "D:\path\to\feather-connect"                  # your checkout
$db = "$checkout\compose.yaml"                            # its Postgres
function fcon { uv run --project $checkout fcon @args }    # Feather Connect's own fcon
function hub { $input | docker compose -f "$checkout\compose.yaml" --profile hub exec -T hub-server fcon @args }    # fcon on your hub
```

**2. Until Feather Connect's first release**, its packages come from your checkout. Serve them in a
window of their own, and leave it running:

```powershell
Set-Location D:\path\to\feather-connect; uv run scripts/product_index.py
```

Then, in the window you work in, and in every new one:

```powershell
$env:UV_INDEX = "feather-connect=http://127.0.0.1:8140/simple/"
```

After pulling changes to the checkout, start the script again, and delete the project's `uv.lock` if it has
one: it holds the checksums of the packages built before. After the release, skip this step, and leave `--bundle` out of the commands below.

**3. Copy the template** into an empty folder. The project is named after the folder, so name it
with lower-case letters, digits and `-` (or add `--package <name>`):

```powershell
New-Item -ItemType Directory D:\Trials\my-rates; Set-Location D:\Trials\my-rates
fcon new --template currency-rates
```

**4. Check it and run its tests.** The check passes with three warnings: the API's sign-in and the
database are set on your hub in step 7, and a read by day can't see a rate taken away.

```powershell
fcon check
fcon test
```

**5. Make the database**, its user, its table and the Postgres package's record of changes. Choose
your own password for `rates_feed`:

```powershell
docker compose -f $db exec -T db psql -U feather -c "CREATE ROLE rates_feed LOGIN PASSWORD 'rates-feed-password'" -c "CREATE DATABASE rates"
Get-Content sql\tables.sql | docker compose -f $db exec -T db psql -U feather -d rates -v ON_ERROR_STOP=1
Get-Content "$checkout\packages\connectors\fcon-connector-postgres\src\fcon_connector_postgres\change_table.sql" | docker compose -f $db exec -T db psql -U feather -d rates -v ON_ERROR_STOP=1
docker compose -f $db exec -T db psql -U feather -d rates -c "GRANT SELECT, INSERT, UPDATE, DELETE ON currency_rate, public.fcon_change TO rates_feed"
```

**6. Put it on your hub.** Put your token in `.env`; `fcon dev` builds the project, puts it on your
hub and runs the flow. This first try stops before the run: it names the settings and secrets the
connections still need.

```powershell
Copy-Item .env.example .env
notepad .env                # FCON_ENV_DEV_TOKEN=<your token>
fcon dev rates-to-postgres --bundle
```

**7. Give your hub its connections, and run the flow.** Set them on your hub's **Connections** page,
or with these commands. The worker runs in Docker, so it finds the checkout's Postgres at `db:5432`:

```powershell
hub connections set rates-api read.sign_in   none --reason trial
hub connections set rates-api read.base_url  https://api.frankfurter.dev --reason trial
hub connections set rates-db write.host      db --reason trial
hub connections set rates-db write.port      5432 --reason trial
hub connections set rates-db write.database  rates --reason trial
hub connections set rates-db write.user      rates_feed --reason trial
hub connections set rates-db write.tls_mode  disable --reason trial
"rates-feed-password" | hub connections set-secret rates-db write.password --reason trial
```

```powershell
fcon dev rates-to-postgres --bundle
```

It says what it read and delivered: every rate since 1 December 2026, all added.

**8. Look at what arrived** in the table, and at the run on your hub's dashboard:

```powershell
docker compose -f $db exec -T db psql -U feather -d rates -c "SELECT rate_date, quote, rate FROM currency_rate ORDER BY rate_date DESC, quote LIMIT 10"
```

**9. Run it again**, now and on another day. Straight away, it reads the last week's rates, finds them
unchanged and writes nothing. Once the API has a new day's rates, it adds one for each currency; a
corrected rate shows as changed.

### Part 1 on Linux and macOS

What each step does is said above. In one window, until Feather Connect's first release:

```sh
cd /path/to/feather-connect && uv run scripts/product_index.py
```

In another:

```sh
checkout=/path/to/feather-connect
fcon() { uv run --project "$checkout" fcon "$@"; }
hub() { docker compose -f "$checkout/compose.yaml" --profile hub exec -T hub-server fcon "$@"; }
db() { docker compose -f "$checkout/compose.yaml" exec -T db psql -U feather -v ON_ERROR_STOP=1 "$@"; }
export UV_INDEX=feather-connect=http://127.0.0.1:8140/simple/    # until the first release

mkdir my-rates && cd my-rates
fcon new --template currency-rates
fcon check
fcon test

db -c "CREATE ROLE rates_feed LOGIN PASSWORD 'rates-feed-password'" -c "CREATE DATABASE rates"
db -d rates < sql/tables.sql
db -d rates < "$checkout/packages/connectors/fcon-connector-postgres/src/fcon_connector_postgres/change_table.sql"
db -d rates -c "GRANT SELECT, INSERT, UPDATE, DELETE ON currency_rate, public.fcon_change TO rates_feed"

cp .env.example .env    # then put your token in it: FCON_ENV_DEV_TOKEN=<your token>
```

With the token in `.env`:

```sh
fcon dev rates-to-postgres --bundle    # stops, naming what the connections need

hub connections set rates-api read.sign_in  none --reason trial
hub connections set rates-api read.base_url https://api.frankfurter.dev --reason trial
hub connections set rates-db write.host     db --reason trial
hub connections set rates-db write.port     5432 --reason trial
hub connections set rates-db write.database rates --reason trial
hub connections set rates-db write.user     rates_feed --reason trial
hub connections set rates-db write.tls_mode disable --reason trial
echo "rates-feed-password" | hub connections set-secret rates-db write.password --reason trial

fcon dev rates-to-postgres --bundle
db -d rates -c "SELECT rate_date, quote, rate FROM currency_rate ORDER BY rate_date DESC, quote LIMIT 10"
```

### Part 2: run it on a server

The same as the guide of any Feather Connect package (`docs/deploy.md` in the checkout): build the
package file with its libraries (`fcon build --bundle`), hand `dist\my-rates-0.1.0.fcon` to
the administrator, who publishes and installs it under **Packages**, then sets the connections under
**Connections**:

| Connection | Setting | Value |
|---|---|---|
| `rates-api` | `read.sign_in` | `none` |
| `rates-api` | `read.base_url` | `https://api.frankfurter.dev` |
| `rates-db` | `write.host`, `write.port`, `write.database`, `write.user` | the database |
| `rates-db` | `write.tls_mode` | `verify-full`, the default, for a database on another machine; `disable` only for a trial's local one |
| `rates-db` | secret `write.password` | the database user's password |

Then switch the version on, test the connections, and switch the flow on under **Flows**: it runs
every 6 hours, the code's schedule.

The rates are Frankfurter's, blended from central banks' and other official sources. They are
reference rates, for information: don't price a payment by them. It asks for no credit, though it
welcomes one.

Feather Connect is not affiliated with or endorsed by Frankfurter. Postgres and PostgreSQL are
trademarks of the PostgreSQL Community Association of Canada. Feather Connect is not affiliated with
or endorsed by it.
