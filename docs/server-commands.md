# The server commands

The server commands reach an environment — one server with its own database, such as staging or
production — from the command line on any machine: a developer's, CI's or an AI agent's. They
never need the database's address and never sign in to the dashboard: they call the server's JSON
API with an API token. Design: OpenSpec change `server-commands` (issue #57), decisions 1 to 6;
ADR 0032. Publishing: OpenSpec change `package-registry` (issue #65); ADR 0043.

| Command | What it does | Least role |
|---|---|---|
| `fcon status --env <name>` | The environment's name, whether it is protected, its live workers, and each flow in the code with its last run | viewer |
| `fcon runs --env <name> [--flow <name>] [--limit N]` | The latest runs, newest first (20 unless told, 1 to 100), each with its failed tasks | viewer |
| `fcon retry <task id> --env <name> [--reason <text>]` | Queues a failed task to run again, at the row version just read | operator |
| `fcon check --env <name>` | The offline check (`docs/project-commands.md`), then what only the environment knows | developer |
| `fcon publish <file> --env <name>` | Sends a package file (`fcon build`'s `dist/<package>-<version>.fcon`) to the environment's registry, which keeps it with every library its lock pins ([Publishing](#publishing-a-package-version)) | operator, or a publishing token |

Every command takes `--json`.

## Tokens

An administrator makes tokens on the server's machine, as `fcon users` is run there: on the
database the server's settings name.

```
fcon tokens add ci --user build-bot --role developer [--personal-data] [--publish] [--expires-in-days 90]
fcon tokens list
fcon tokens revoke ci
```

- A token is `fcon_` and 43 URL-safe characters. `add` prints it once; the server keeps only its
  SHA-256, and `list` never shows it.
- A token belongs to a user (`--user`), and never acts above them. Give CI and agents users of
  their own (`fcon users add build-bot --role developer`). An unknown or disabled user is refused;
  `list` shows each token's user.
- Its role is viewer, operator or developer. No token is an administrator's: administration stays
  on the server's machine. At each request the token acts with the lower of its own role and its
  user's role now: make the user a viewer (`fcon users set-role build-bot viewer`) and their
  operator's token can no longer retry.
- While its user is disabled (`fcon users disable build-bot`), a token is refused like an unknown
  one; enabling the user brings it back, unless it was revoked or has expired. Users are never
  removed, only disabled.
- `--personal-data` grants it personal data unmasked, and only when its user has that grant too:
  the grant is carried with the token's caller, but no command uses it yet; `fcon query` (issue
  83) will.
- It lasts 90 days unless told, at most 365. `revoke` stops it at once. Making and revoking are
  in the audit log; the token's actions are recorded as `token:<id>`.
- `--publish` makes a token that may only publish package versions, for CI: every other route
  refuses it, saying the token may only publish, so a leaked one can't change what runs or read
  any data. It is an operator's or a developer's, for a user who is an operator or above; below
  that it is refused, saying a token that may only publish needs an operator. `list` shows each
  token's scope: `all` or `publish only`.
- A token lives in one server's database, so it works only in that environment. Its name is 1 to
  64 of `a-z`, `0-9`, `.`, `_` and `-`, unique in the tenant, revoked or not.

## Naming an environment

`--env <name>` takes letters, digits, `-` and `_`. The command line looks for, in order:

| What | First | Else |
|---|---|---|
| The address | `FCON_ENV_<NAME>_URL` | `url` under `[environments.<name>]` in `fcon.local.toml` |
| The token | `FCON_ENV_<NAME>_TOKEN` | `token` under `[environments.<name>]` in `fcon.local.toml` |

`<NAME>` is the name upper-cased, `-` as `_`: `--env eu-staging` reads `FCON_ENV_EU_STAGING_URL`.
`fcon.local.toml` is the project's (found from the current folder upwards), else the current
folder's; git ignores it.

```toml
# fcon.local.toml
[environments.staging]
url = "https://staging.example.com"
token = "fcon_..."
```

- Neither ever comes from `fcon.toml`: a checked-in address paired with your own token could send
  that token to a host a cloned project names. An `[environments]` table in `fcon.toml` is
  refused.
- An address must start with `https://`, except to this machine (`localhost`, `127.0.0.1`,
  `::1`), and names no user or password (`https://user:...@host` is refused): the token says who
  you are. Anything else is refused before a byte is sent. A query or fragment in the address is
  dropped, and messages show only its `scheme://host:port`.
- Spaces and line breaks around the token are dropped; a token with any other character than
  letters, digits, `-` and `_` is refused, without showing it.
- A redirect is never followed: it would carry the token elsewhere. Give the address the server
  answers at itself.
- A command waits at most 60 seconds at each step: to connect, and for each part of the answer
  (a server answering slowly but steadily can take longer). An answer over 5 MB is not the API's.
- A call to this machine never goes through a proxy, as plain http would show the proxy the
  token; a call elsewhere uses the proxy your settings name (`HTTPS_PROXY`), through which https
  stays encrypted.

## Publishing a package version

```
fcon build                                    # writes dist/shop-flows-1.3.fcon
fcon publish dist/shop-flows-1.3.fcon --env staging
```

- The command first reads the file's manifest and lock as the server will: a file that is not a
  package file, or whose name, version, summary or lock the registry would refuse, is refused
  before a byte is sent, naming the check (`publish-file`, `publish-description`, `publish-lock`).
- It computes the file's SHA-256, its checksum, then sends the file, read from disk as it goes,
  in one request: `PUT /api/v1/packages/<package>/<version>`, the package and version from the
  manifest, with its length and `X-Fcon-Checksum`. The server checks the length against its file
  cap before reading, the checksum, the description, the flow library's version (the contract)
  and the lock, and keeps every library the lock pins: from the file when it was built with
  `--bundle`, else fetched from the environment's package indexes (`fcon registry indexes`),
  each checked against the lock's hash.
- It waits up to 15 minutes for the answer, as fetching the libraries can take minutes.
- It answers what was kept, one line per library and where it came from: `fetched` from an
  index, `bundled` in the file, or `kept` already by the registry:

  ```
  published shop-flows 1.3, checksum 4f1c...e2
    tidy-dates 2.1 (fetched)
  ```

- The same file again answers `shop-flows 1.3 is already published, checksum 4f1c...e2`, exit
  code 0. Another file under the same version is refused (`publish-version`): raise the version.
  An upload cut off halfway can be sent again.
- A refusal prints the server's problem and what to do, exit code 2: a viewer's token
  (`not-allowed`, publishing needs an operator), the file cap (`publish-size`), the registry's
  quota (`publish-quota`), the token's or user's publishes an hour (`publish-rate`), an index out
  of reach (`publish-index`), or a check of the file.
- Publishing needs no reason in a protected environment: a published version changes nothing
  that runs. Every publish and refusal is in the audit log, with the token or user that sent it.

## The registry's indexes and limits

An administrator sets, on the server's machine as `fcon tokens` is run there, the package indexes
a publish fetches libraries from and the registry's limits. Every change is in the audit log.

```
fcon registry indexes add https://packages.example.com/simple/ [--username ci-reader] [--password]
fcon registry indexes list
fcon registry indexes remove https://packages.example.com/simple/
fcon registry limits [--file-mb 500] [--quota-gb 10] [--publishes-per-hour 20]
```

- An index is the address of its simple API (PEP 691, or PEP 503), over https (http only to this
  machine), with no username, password, query or fragment in it. The indexes are asked in the
  order they were added. With none listed, PyPI's, `https://pypi.org/simple/`, is asked; once
  one is listed, only the listed ones are: list PyPI's too to keep it. An index may be on a
  private network (a company's index); a file it sends the server to on another host must be on
  the public internet, unless the server reaches the outside through a proxy (`HTTPS_PROXY`),
  which then decides where it may go. Only Python project names are asked for, and only pages
  under the index's own address.
- `--password` asks for the index's password on a terminal (twice), else reads one line of
  stdin. It is sealed with `FCON_ENCRYPTION_KEY` (set it as the server has it) and never shown
  again: `list` says only `set` or `not set`. To change a username or password, remove the
  index and add it again.
- `limits` with no option shows the limits; each option changes one, and the command shows them
  all after. A file's size is in MB and the quota in GB (decimal), each a whole number from 1 to
  1,000,000. The defaults: 500 MB a file, 10 GB in all, 20 publishes an hour per token or user.

## A protected environment

A server started with `FCON_PROTECTED=on` needs a reason for every change made through the API:
`fcon retry` without `--reason` is refused, saying the environment needs a reason, and the
refusal is in the audit log. The reason, at most 500 characters on one line (no control
character), goes on the change's audit record.

## `fcon check --env`

The command line sends the environment the package's catalog (what `fcon build` writes) and the
names of the settings `fcon.toml` gives values, never their values. The server adds one kind of
finding, an error:

| Code | When |
|---|---|
| `setting-without-value` | a source's or destination's setting with no default in the code, no value in `fcon.toml`, and no operator's value in that environment |

Names shared with another package need no check: recording takes only names prefixed with the
package's own. With an environment, the offline warning `setting-without-value` gives way to the environment's
answer. A package that cannot be imported, or whose name the catalog cannot take, is not sent.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Fine |
| 1 | `fcon check --env`: a finding is an error |
| 2 | A problem a person fixes: a bad argument, no address or token, an address not https, the server out of reach or silent, the token not valid, a role too low, no reason in a protected environment, a task changed or not retryable, a package file or publish refused |

## The JSON answer (schema 1)

With `--json` a command prints one JSON object on stdout, in the project commands' form
(`docs/project-commands.md`): `schema`, `command`, `ok`, `exit_code` and `findings`, then the
command's own fields. Later versions only add fields. A problem is one finding, `level` `error`,
its `where` `environment <name>`, and the `code` below or the server's own.

| Field | In | Meaning |
|---|---|---|
| `environment`, `protected`, `live_workers` | `status` | the server's environment name (`FCON_ENVIRONMENT`), whether it is protected, how many workers were heard from in the last 30 seconds |
| `flows` | `status` | each flow in the code, by name: `name`, `last_run_state` (`queued`, `running`, `succeeded`, `failed`, `cancelled`, `skipped`, or `null` before its first run), `last_run_at` (ISO 8601, or `null`) |
| `runs` | `runs` | newest first: `id`, `flow`, `state`, `started_by`, `created_at`, `failed_tasks` (`id`, `kind`, `row_version`) |
| `task` | `retry` | the task as it is now: `id`, `kind`, `state` (`queued`), `row_version`, `flow` |
| `environment` | `check --env` | the name given to `--env`, beside the fields `fcon check` gives |
| `package`, `version`, `checksum`, `already` | `publish` | the version kept, its file's SHA-256, and whether it was published already |
| `libraries` | `publish` | each library kept for the version: `name`, `version`, `filename` (its wheel), `source` (`fetched`, `bundled` or `kept`) |

The command line's own codes: `bad-environment-name`, `environments-in-project`, `no-address`,
`no-token`, `bad-token`, `address-not-https`, `address-has-user`, `bad-toml`, `token-not-valid`,
`redirect-refused`, `cannot-reach`, `no-answer`, `unexpected-answer`, `file-unreadable` (no
package file at the path given), `publish-file`, `publish-description` and `publish-lock` (a
package file refused before it is sent, `where` its path), and `usage` for a bad argument.

## The API

The commands call `/api/v1/` with `Authorization: Bearer <token>`; a program can too. Every
route checks the token: a missing, unknown, revoked or expired one, or one whose user is disabled, gets the same 401, logged on
the server with the request id, never the token. Requests work in the token's tenant. A body is
one JSON object of at most 1 MB, except a publish's, which is the package file. A flow's name
asked for is at most 300 characters; neither it nor a reason holds a control character.

| Route | Body | Answer |
|---|---|---|
| `GET /api/v1/status` | | the status fields above |
| `GET /api/v1/runs?flow=<name>&limit=<1-100>` | | `{"runs": [...]}` |
| `GET /api/v1/tasks/<id>` | | the task |
| `POST /api/v1/tasks/<id>/retry` | `{"row_version": N, "reason": "..."}` | the task, queued |
| `POST /api/v1/check` | `{"catalog": {...}, "settings": {"<full name>": ["<setting>", ...]}}` | `{"findings": [...]}` |
| `PUT /api/v1/packages/<package>/<version>` | the package file, with `Content-Length` and `X-Fcon-Checksum` (its SHA-256, 64 lower-case hex digits) | the `publish` fields above |

A refusal is `{"error": {"code", "message", "fix"}}`:

| Status | Code | When |
|---|---|---|
| 400 | `upload-cut-off` | the publish's body ended before its length: publish again |
| 401 | `token-not-valid` | no live token |
| 403 | `not-allowed` | the token's role is below the action's (the refusal is audited), or a token that may only publish asked for anything else |
| 404 | `not-found` | no task of the tenant has the id |
| 409 | `changed-by-someone-else` | the task is no longer at the row version sent |
| 409 | `not-retryable` | only a failed deliver task, or a failed seal task of a day's run still open, is retried; a failed run is started again |
| 409 | `publish-version` | the version is published already with another checksum |
| 411 | `length-required` | a publish without `Content-Length` |
| 413 | `body-too-large` | a JSON body is over 1 MB |
| 413 | `publish-size`, `publish-quota` | the file is over the file cap, or the registry's quota is used up |
| 422 | `needs-a-reason` | a change in a protected environment without a reason |
| 422 | `bad-request` | a parameter or body not of the form above |
| 422 | `publish-checksum`, `publish-description`, `publish-contract`, `publish-lock`, `publish-file` | the publish's check of that name refused the file |
| 429 | `publish-rate` | the token or user has published as many versions in the last hour as it may |
| 502 | `publish-index` | a package index could not be reached for a library |
| 503 | `database-unavailable` | the server cannot reach its database |

There are no API description pages, no CORS headers and no cookies; a change sent from another
site's page (its `Origin` not the server's) is refused.
