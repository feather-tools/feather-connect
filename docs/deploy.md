# Deploying Feather Connect

Feather Connect runs from one container image, `fcon`, in two ways: on one machine of your own
with Docker Compose, or on a cloud host that runs containers. The reasons are in
[ADR 0015](../adr/0015-container-setup.md).

In the examples, the site is `connect.example.com` and the Postgres server is
`pg.example.internal`. Put your own names in their place.

## What you need, both ways

- **The image `fcon`**, from a release: `ghcr.io/feather-tools/fcon`, for amd64 and arm64
  processors. Name it by its digest (`@sha256:...`), the fingerprint of its exact contents, so Docker
  refuses any other image. A release's notes and its setup file give the digest. The same image
  runs the upgrade (`fcon db upgrade`) and the product
  (`fcon server`, its default command).
- **A Postgres 18 server.** Feather Connect needs Postgres 18 or later
  ([ADR 0004](../adr/0004-postgres-18-only.md)). A host's one-click Postgres may default to an
  older version: choose 18. On an older server the product starts but is not ready, and its log
  says which version it found.

### The administrator's one-time SQL

The database administrator runs this once on the Postgres server, as a user who may create users
and databases:

```sql
CREATE ROLE fcon LOGIN PASSWORD '<owner-password>';
CREATE ROLE fcon_app LOGIN PASSWORD '<app-password>';
CREATE DATABASE fcon OWNER fcon;
```

- `fcon` is the owner user: the upgrade signs in as it and creates the schema `fcon` and its
  tables.
- `fcon_app` is the app user: the product signs in as it.
- Nothing else is needed. The first `fcon db upgrade` creates the schema and grants the app user
  its rights: to use the schema, and to read and write its tables, except the audit log, which it
  may only read and add to. The upgrade grants them again each time it runs.
- Postgres lets every user connect to a new database. If your server has taken that right away
  from everyone (`REVOKE CONNECT ... FROM PUBLIC`), also run
  `GRANT CONNECT ON DATABASE fcon TO fcon_app;`.
- An administrator who is not a superuser (often so on a managed Postgres) must be a member of
  `fcon` to make it the database's owner: run `GRANT fcon TO <administrator>;` before
  `CREATE DATABASE`.

Passwords: long and random. Hex is suggested, for example `openssl rand -hex 32`, because it can
go into a database address as it is. Any other password must be percent-escaped in an address
(`@` becomes `%40`, `/` becomes `%2F`, and so on). In `.env`, Docker Compose also reads `$`
as the start of a variable: write a `$` in a password as `$$`.

The two database addresses are then:

```text
postgresql://fcon:<owner-password>@pg.example.internal:5432/fcon
postgresql://fcon_app:<app-password>@pg.example.internal:5432/fcon
```

### Checking the signature (optional)

Pinning the digest already makes sure you run the image the release names. The signature proves one
thing more: that this repository's own release workflow built it. With
[cosign](https://docs.sigstore.dev/cosign/system_config/installation/) installed, version 3.1 or later, for version 0.2.0:

```sh
cosign verify ghcr.io/feather-tools/fcon@sha256:<digest> \
  --certificate-identity https://github.com/feather-tools/feather-connect/.github/workflows/publish.yml@refs/tags/v0.2.0 \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

It prints the signature's claims, or fails: then don't run the image. An older cosign may find no
signature on an image that has one.
Take the digest from the setup file, not from the notes, whose text can be edited later. What the
image contains is listed inside it, in SPDX:

```sh
docker buildx imagetools inspect ghcr.io/feather-tools/fcon@sha256:<digest> \
  --format '{{json (index .SBOM "linux/amd64")}}'
```

## One machine

A release's setup file holds `compose.yaml`, `Caddyfile` and `.env.example`. From a checkout, for
development, `deploy/compose.yaml` is the same setup with an image built on the spot. This guide
writes the commands for a release's setup, run in its folder. In a checkout, add
`-f deploy/compose.yaml` after `docker compose`, and `--build` to `up`.

`compose.yaml` runs four containers:

- `migrate` runs `fcon db upgrade` once, as the owner user, and stops.
- `server` runs `fcon server`, as the app user. It starts only when `migrate` succeeded.
- `worker` runs `fcon worker` as the app user of the database, from the same image. It needs only
  the database address and the encryption key, never the secret key. Until packages are installed
  for it, it hosts none: `fcon workers` shows it live, and lists the versions waiting work needs
  that no worker hosts. Its container alone runs as root, to keep package hosts apart (below).
- `caddy` serves the site over https, with a certificate it gets and renews, and sends plain http
  on to https. It starts when `server` is healthy. Only Caddy opens ports on the machine.

Postgres is not part of the setup, and the setup holds no data.

### Before you start

- Docker with Compose, on Linux.
- The site's name (`connect.example.com`) points at the machine.
- Ports 80 and 443 reach the machine from the internet, so Caddy can get the certificate.
- The machine can reach the Postgres server.

### Start it

Download `feather-connect-<version>-setup.zip` from
[the release](https://github.com/feather-tools/feather-connect/releases), then:

```sh
unzip feather-connect-0.2.0-setup.zip
cd feather-connect-0.2.0-setup
cp .env.example .env
```

Fill in `.env`: the site's name, the two database addresses and the secret key
(`openssl rand -hex 32` makes one). It holds passwords: let nobody else read it, and never put it in
git. Then:

```sh
docker compose up -d
```

What happens, in order. Each step waits for the one before it:

1. Docker fetches the release's image.
2. `migrate` upgrades the database. If it fails, nothing more starts.
3. `server` starts and becomes healthy.
4. `caddy` starts, gets the certificate and serves the site.

A missing setting stops the command at once, with the name of the setting to set.

Check it: `https://connect.example.com/readyz` answers 200, with the status `ready`, once the
product can use its database.

### Package hosts kept apart

A worker runs each package's code in a process of its own, a *host*. In the image, each running
host is also its own operating-system user, from a pool the image makes (`fcon-host-1` to
`fcon-host-8`; `FCON_HOST_USERS` says 8): it holds no special right and can gain none, has its own
working and temporary folder under `/var/lib/fcon/hosts`, and its limits on memory, processes and
open files. So one package can read neither another's process or files nor the worker's, whose
environment holds the database password (ADR 0046, which amends ADR 0015).

For that the `worker` container runs as root, with every capability dropped but `CAP_SETUID`,
`CAP_SETGID` (start a host as its pool user, with no other group), `CAP_CHOWN` (hand each user
its folder) and `CAP_KILL` (kill a pool user's processes, to stop its host and before its next),
and keeps `no-new-privileges`, which governs the programs a host starts, not the
switch. `init: true` reaps what a stopped host leaves. The server and the upgrade still run as the
ordinary user `fcon`. Hosts still reach the network.

**Check the machine first.** Some machines or container runtimes forbid switching users (a
security module such as AppArmor or SELinux, a rootless runtime, some cloud services). Before
relying on it, run on the machine itself:

```sh
docker compose run --rm --no-deps worker worker --check-isolation
```

It runs each step a worker needs (Linux, root, the four rights, the pool's users, at most one
task at once per pool user, the hosts' folders, a test host started as `fcon-host-1`, then
`fcon-host-1` reading the cache of environments) and
prints each as `ok` or `no`. When all pass it ends with "Package hosts can run isolated on this
machine." and exit code 0; when one fails, with exit code 2, the step, what it found and what to
do. A worker runs the same steps when it starts, and refuses to start, in the same words, when one
fails.

**Running hosts unisolated, on purpose.** On a machine that can't allow it, set
`FCON_HOSTS_UNISOLATED=on` for the worker. Hosts then run as the worker's own user, as before:
package code can read the worker's database password and other packages' processes and files.
`fcon workers` shows the worker as `unisolated`, its start is in the audit log, and every
dashboard page tells an operator so.

### The first administrator

Nobody can sign in until there is a user. Make the first administrator one of two ways:

- **From the command line**, once the setup is up. It asks for the password twice; the first
  user keeps the password typed, and is always an administrator:

  ```sh
  docker compose exec server fcon users add admin@example.com
  ```

  The same works on a setup that is not running: `docker compose run
  --rm server users add admin@example.com` (the image's command is `fcon` already).
- **From the settings:** set `FCON_FIRST_ADMIN=admin@example.com` in `.env` before the
  first start. When the server starts with no users, it makes that user an administrator with a
  one-time password and writes the password in its log, once:
  `docker compose logs server`. Sign in with it and choose your own.
  Once there is a user, the setting does nothing; remove it.

Then add the others, on the dashboard's **Administration**, **Users**, or from the command line:
`fcon users add <name> --role operator` (or `viewer`, `--admin`). A developer has no user on a
production server: they hand the package file they built to an administrator, who publishes it on
the **Packages** page. On a team's test server a developer gets the operator role. Their password works once: they choose their own at the
first sign-in. `fcon users list`, `disable`, `enable` and `set-role` do the rest.

### The visitor's address

The server records each visitor's address with every sign-in, and slows guessing by it. Behind
Caddy, the address the server sees is Caddy's; the visitor's own is in the `X-Forwarded-For`
header Caddy adds. The server believes that header only from the proxies `FCON_TRUSTED_PROXIES`
names.

`compose.yaml` sets it to Docker's private ranges, `172.16.0.0/12,192.168.0.0/16,10.0.0.0/8`,
because Caddy's address on the setup's network is not fixed. That is safe in this setup: the
server opens no port on the machine, so only the setup's containers and the machine itself reach
it, and Caddy replaces any `X-Forwarded-For` a visitor sends with the one address it saw. If you
give Docker other address pools, set `FCON_TRUSTED_PROXIES` in `.env` to cover them.

Where Docker hides the visitor's address from Caddy (Docker Desktop, or IPv6 without
`ip6tables`), every visitor arrives from one address, so the slowing by address slows everyone
at once. A Linux machine taking visitors over IPv4 is fine.

### Package files while they arrive

A package file published on the dashboard, up to 500 MB unless an administrator raises the limit, is
written to disk while it arrives and removed when the request ends; the registry keeps its own copy
in Postgres. The server's disk is read-only and its `/tmp` is memory, so `compose.yaml` gives
it the volume `server_uploads` and names it in `TMPDIR`. Leave twice the largest file free there: a
server receives two at a time. On a host with a writable disk, nothing is needed; where `/tmp` is
memory, set `TMPDIR` to a folder on disk.

### Logs

```sh
docker compose ps -a
docker compose logs migrate
docker compose logs server
docker compose logs caddy
```

- `migrate` prints `applied <file>` for each upgrade and ends with
  `the database is up to date: N upgrades applied.`, or prints
  `the database was already up to date.`
- `server` warns that it can be reached from other machines: that is expected, since it listens
  on the setup's own network, behind Caddy.

### A new version

Read the release's notes first. Download its setup file and unpack it beside the one you run, then
bring your settings along, and any compose file of your own. Make again any change you made in
`compose.yaml` or `Caddyfile` themselves: the new folder has fresh ones.

```sh
unzip feather-connect-0.3.0-setup.zip
cp feather-connect-0.2.0-setup/.env feather-connect-0.3.0-setup/
cd feather-connect-0.3.0-setup
docker compose pull
docker compose run --rm migrate
docker compose up -d
```

Both folders run the same setup, named `fcon`, so the new one takes the old one's place and keeps its
volumes. Keep the old folder: going back is `docker compose up -d` in it.

**Coming from a checkout:** the same steps, with the checkout's settings:
`cp feather-connect/deploy/.env feather-connect-0.3.0-setup/`. The setup is named `fcon` there too, so its
volumes stay. Going back is `docker compose -f deploy/compose.yaml up -d` in the checkout, as you left it.

`docker compose run --rm migrate` upgrades the database while the old server keeps serving: upgrades only add,
so the old version keeps working on the upgraded database. If it fails, it says why, and nothing
else has changed: fix the cause, often the database's address or its server, and run it again. An
upgrade that failed leaves the upgrades before it in place, and the next run carries on from
there. `docker compose up -d` then replaces the server; its own upgrade step finds nothing left to do.

Running only `docker compose up -d` also upgrades first, but Compose stops the old server before the
upgrade runs: if the upgrade then fails (`service "migrate" didn't complete successfully`), the
new server does not start, and the site answers with an error until the upgrade succeeds.

### The upgrade that stops the workers first

One upgrade needs the workers stopped while it runs: `20261226T1800Z_newest_version_wins` (the
newest version of a record wins, #206). `fcon db status` lists it among the upgrades waiting. If it
is there, stop the workers before the upgrade, and start them again only with the new version. Every
release holds this upgrade, so it concerns only a setup built from a checkout before the first one.
Bring its settings along (Coming from a checkout, above), then in the new release's folder:

```sh
docker compose pull
docker compose stop worker
docker compose run --rm migrate
docker compose up -d
```

Why: from this version on, a seal compares every copy with the kept record by its tickets, so an
older copy never overwrites a newer one, and a full read deletes only what its source, asked by
key, says is gone. A worker of the previous version does neither: it seals by the old rules, and
still deletes every record a list left out. Beside the new version it could write an older copy over
a newer one. So no old worker may run once the upgrade is in.

The server goes on during those minutes, and so do webhooks: events are stored in the inbox, and
runs and tasks wait in the database. The new workers take them all up when they start. A read an
old worker left finished but not sealed has no tickets, so the new seal treats it as "not sure"
against anything read since, and asks the source again. Nothing has to be read again.

To go back to the previous version: stop the workers, cancel the runs that still have an open read,
and put the previous version back. It ignores the new columns, and deletes by its own rules again.

On a cloud host, scale the worker service to none before the deploy whose pre-deploy step runs
this upgrade, and back up once the new version is live.

### A Postgres on the same machine

The containers reach the machine itself as `host.docker.internal`:

```text
postgresql://fcon_app:<app-password>@host.docker.internal:5432/fcon
```

Postgres must listen on Docker's bridge, not only on `localhost`, and allow Docker's networks:

- `postgresql.conf`: `listen_addresses = 'localhost,172.17.0.1'` (the bridge's address; see
  `ip addr show docker0`).
- `pg_hba.conf`: `host fcon fcon,fcon_app 172.16.0.0/12 scram-sha-256` (the setup gets a network
  of its own in that range).

Then reload Postgres.

### A DuckDB file

A flow can write to, and read from, a DuckDB file on the worker's machine
(`packages/connectors/fcon-connector-duckdb`). Give the file a folder of its own, outside the setup,
and hand that folder to the `worker` container in a file beside `compose.yaml`, such as
`compose.duckdb.yaml`:

```yaml
services:
  worker:
    volumes:
      - /srv/analytics:/data/analytics
```

Name both files in every command: `docker compose -f compose.yaml -f compose.duckdb.yaml ...`.
Then, on the machine:

1. Make the file with its tables and its record of changes (the package's README has the SQL), in
   `/srv/analytics`. The connector never makes a file.
2. Let the package hosts use it. Each runs as a user of its own, with no group in common, so the
   file and its folder must be open to every user:
   `chmod 777 /srv/analytics` and `chmod 666 /srv/analytics/shop.duckdb`. To keep the machine's own
   users out, put the folder inside one only root may enter; Docker mounts it all the same.
3. Set the connection's `database` to the path inside the container, `/data/analytics/shop.duckdb`.

Every flow package on that worker can then open the file. For data another package must not see, use
MotherDuck, where each connection has its own token, or Postgres.

Use a local disk, not a network share. Any worker may run any flow, so every worker must find the folder
at the same path: run them all on this machine, each with the volume. With workers on several machines,
use MotherDuck. A report tool that keeps the file
open stops deliveries until it closes it (`docs/runbook.md`).

### MotherDuck

For a MotherDuck database, DuckDB downloads its MotherDuck extension, a signed program library, into the
package host's own folder on first use. Docker lets no program run from that folder, so change its
line under `tmpfs:` of the `worker` in `compose.yaml`:

```yaml
      - /var/lib/fcon/hosts:mode=0755,exec
```

Make this change again in each new release's folder. A package's code can then also run other programs it writes there; it stays its own user, with no
right and no other package's files. The worker must reach `extensions.duckdb.org` and MotherDuck over
https. This has not been tried in the production setup yet.

## A cloud host that runs containers

The same image runs twice per deploy: once for the upgrade, then as the product.

- **The image.** `ghcr.io/feather-tools/fcon@sha256:<digest>`, with the digest from the release's setup
  file or notes. A host that can't name an image by digest can name its version,
  `ghcr.io/feather-tools/fcon:0.2.0`. Only that name could one day lead to another image; a digest can't.
- **The database.** A Postgres 18 server, with the administrator's one-time SQL run on it. If the
  host offers its own Postgres, choose version 18.
- **The settings.** `FCON_DATABASE_URL`, the app user's address. `FCON_MIGRATION_DATABASE_URL`,
  the owner user's address, is needed only by the pre-deploy step; if the host lets you set a
  variable for that step alone, keep it there. The pre-deploy step needs both: it upgrades as the
  owner and grants its rights to the user of `FCON_DATABASE_URL`.
- **The pre-deploy command:** `fcon db upgrade`. If it fails, the deploy stops there, and its
  log says why.
- **The start command:** leave it empty. The image's default is `fcon server`.
- **The port.** The product listens on the port the host gives in `PORT`. To choose it yourself,
  set `FCON_PORT`.
- **The health check:** the path `/readyz`, which answers 200 when the product can use its
  database. For a liveness check, use `/healthz`, which answers while the process runs.
- **https** comes from the host's proxy. The product itself speaks plain http. The session
  cookie is always marked secure, unless the product listens on its own machine only.
- **The secret key.** Set `FCON_SECRET_KEY` to at least 32 random characters
  (`openssl rand -hex 32`), as a secret variable of the host. The product does not start
  without it.
- **The encryption key.** Set `FCON_ENCRYPTION_KEY` to a Fernet key, another than the secret
  key, for the product and for its workers, before an operator sets the first connection secret.
  Make one with `python -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"`.
- **The visitor's address.** Set `FCON_TRUSTED_PROXIES` to the addresses or ranges the host's
  proxy connects from, if the host says. If it does not, and only the host's proxy can reach the
  container (no public port of its own), set `*`: then the server believes whoever connects, but
  only the last address in `X-Forwarded-For`, the one the proxy saw. Never set `*` where anyone
  else can reach the container. Unset, the server records the proxy's address, and its log
  warns once: `warning: requests carry X-Forwarded-For, but no proxy is trusted; set
  FCON_TRUSTED_PROXIES.`
- **The first administrator.** Set `FCON_FIRST_ADMIN` before the first deploy, and read the
  one-time password in the product's log; or run `fcon users add <name>` in the host's shell for
  the service, if it has one.
- **A host that reaches containers over IPv6 only:** set `FCON_HOST=::`.

## The settings

| Name | Where | What |
|---|---|---|
| `FCON_DOMAIN` | One machine (`.env`) | The site's name, such as `connect.example.com`. Caddy gets its certificate. |
| `FCON_DATABASE_URL` | Both | The app user's database address. Required. |
| `FCON_MIGRATION_DATABASE_URL` | Both, for the upgrade only | The owner user's database address. Unset: the upgrade uses `FCON_DATABASE_URL`. |
| `PORT` | A cloud host | The port to listen on, given by the host. Default 8080. |
| `FCON_PORT` | Either | The port to listen on; wins over `PORT`. |
| `FCON_HOST` | Either | The address to listen on. The image sets `0.0.0.0`; `::` for IPv6. |
| `FCON_LOG_FORMAT` | Either | `text` or `json`. Unset: text on a terminal, one JSON object per line elsewhere. |
| `FCON_SECRET_KEY` | Both | At least 32 random characters, signing the sign-in form. Required. Make one with `openssl rand -hex 32`. |
| `FCON_ENCRYPTION_KEY` | Both, server and worker | A Fernet key (32 random bytes in URL-safe base64, 44 characters), another than `FCON_SECRET_KEY`, encrypting connection secrets in the database (ADR 0036). Unset: secrets can't be set, and tasks get none. Keep a copy apart from the database's backups; losing it means setting every secret again. |
| `FCON_SIGN_IN_ALLOW_HTTP` | Server and worker, and `fcon` commands that change or test connections or run flows | `true` lets a connection's side sign in over plain http, with OAuth2, an API key or a user and password: only for simulated systems in development. Default `false`: a sign-in at an http address fails (#88), and the server refuses to save such an address for a side whose operator chooses its sign-in (#210). A side with no sign-in may use http either way. Set it the same for the server and the workers. Never set it in production. `compose.yaml` gives it to the worker only. |
| `FCON_ENCRYPTION_KEY_PREVIOUS` | Both, while changing the key | The old encryption key, so secrets sealed under it still open. Remove it once `fcon secrets reseal` says so. |
| `FCON_SECRET_KEY_PREVIOUS` | Both, while changing the key | The old key, so sign-in forms already open still work. Remove it a day later. |
| `FCON_FIRST_ADMIN` | Either | A user name: on a start with no users, made an administrator with a one-time password, written in the log once. |
| `FCON_TRUSTED_PROXIES` | Both | The proxies whose `X-Forwarded-For` is believed: addresses or ranges, comma-separated, or `*` where only the proxy can reach the server. Unset: none. The setup on one machine sets Docker's private ranges. |
| `FCON_PROTECTED` | Either | `on` marks a protected environment: every change to an operator setting needs a reason (`--reason`), and a change without one is refused and recorded. Default `off`; the one-machine template sets it `on`. |
| `FCON_ENVIRONMENT` | Either | The install's name, shown on every page, such as `production` or `staging`. Default `development`. |
| `FCON_DATABASE_POOL_SIZE` | Either | The product's connections to the database. Default 5. |
| `FCON_DATABASE_PREPARE` | Either | `off` behind a connection pooler that cannot keep prepared statements. Default `on`. |
| `FCON_WORKER_TASKS` | Worker | Tasks a worker runs at once. Default 4. From 2 up, the last one is kept for urgent work (events, syncs by hand), so 4 run at most 3 scheduled reads and their deliveries; with a pool of host users, at most its size (8), or the worker refuses to start. |
| `FCON_WORKER_RETRY_WAIT` | Worker | Seconds before a task that met a passing error (the other system busy or out of reach) is tried again; each later wait doubles, up to 15 minutes. Default 60. A task gets 6 tries. |
| `FCON_HOST_USERS` | Worker, set by the image | The number of host users the image makes. Set: hosts run each as a pool user, or the worker refuses to start; unset (a developer's machine): hosts run as the worker's own user. Leave it as the image sets it. |
| `FCON_HOSTS_UNISOLATED` | Worker | `on` runs hosts as the worker's own user on purpose, where the machine can't keep them apart: package code can then read the worker's database password; shown in `fcon workers` and on every dashboard page, and audited. Default `off`. |
| `FCON_HOST_MEMORY_MB` | Worker | The address space one host may use, in MB. Default 4096. A host past it ends as out of memory; its task is tried again. |
| `FCON_HOST_PROCESSES` | Worker | The processes a host's pool user may run at once. Default 256. Set only when hosts run as pool users. |
| `FCON_HOST_OPEN_FILES` | Worker | The files one host may hold open. Default 1024. |
| `FCON_WORKER_CACHE` | Worker | The folder of the environments of installed versions, the worker's, read by every host. Default `/var/cache/fcon/environments` with a pool of host users (the image), else `~/.cache/fcon/environments`; every pool user must be able to enter and read it. The one-machine setup keeps it in a volume. |

**Changing the secret key:** set the new one as `FCON_SECRET_KEY` and the old one as
`FCON_SECRET_KEY_PREVIOUS`, restart, and remove the old one a day later. Signed-in users stay
signed in: sessions are kept in the database, not signed with the key.

**Changing the encryption key:** set the new one as `FCON_ENCRYPTION_KEY` and the old one as
`FCON_ENCRYPTION_KEY_PREVIOUS`, for the product and its workers, and restart; run
`fcon secrets reseal` in the server's container, which encrypts every stored secret again under
the new key; and remove the old one once it says so. The steps are in the runbook,
[Changing the key secrets are encrypted with](runbook.md#changing-the-key-secrets-are-encrypted-with).

## The connectors your flows use

The image holds no connector. A flow package's lock names the connectors it uses, and the server
fetches them when the package is published, from its own list of package indexes. The built-in
connectors are on Feather Connect's index, so an administrator adds it once, and PyPI beside it, which
is asked only while the list is empty:

```sh
fcon registry indexes add https://feather-tools.github.io/feather-connect/simple/
fcon registry indexes add https://pypi.org/simple/
```

A server that reaches no index takes a package built with its libraries inside (`fcon build --bundle`).

## Backups

Backups are the database administrator's: the setup holds no data. How to make them, how to
restore to a point in time, and the drill that rehearses it, are in the runbook:
[Backups and a restore to a point in time](runbook.md#backups-and-a-restore-to-a-point-in-time).
