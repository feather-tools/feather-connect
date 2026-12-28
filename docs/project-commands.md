# The project commands

A developer's project is a folder holding one package of flows and connectors. The project
commands work on it offline, on the developer's machine or in CI: they never reach the server or
its database, but for `fcon check --env`, which asks the server's API. Design: issue #49 point 7; build: issue #52; ADR 0027.

| Command | What it does |
|---|---|
| `fcon new flow <name>` | Adds a flow and its test; in a folder with no project, makes the project first (named after the folder, or `--package <name>`). The new project takes Feather Connect's own packages from its package index, `https://feather-tools.github.io/feather-connect/simple/`, and every other library from PyPI; to use a built-in connector, `uv add fcon-connector-postgres` |
| `fcon new connector <name>` | Adds a connector (its settings, a source and a destination) and the connector kit's checks |
| `fcon new --template <name>` | Copies a template installed beside `fcon` (a package naming its module under the entry point group `fcon.templates`) into a folder with no project, as a project of its own: named after the folder, or `--package <name>`. Takes no kind or name. Refused, writing nothing: a template not installed (the answer names those that are), a folder that holds a project, a file that exists |
| `fcon check` | Imports the package's declarations, runs no flow, and lists every finding |
| `fcon run <flow>` | Runs the flow once, in memory, with the project's and the local settings; prints the counts and each route's results |
| `fcon test [pytest arguments]` | Runs the project's tests with pytest |
| `fcon build [--bundle]` | Checks the project; then pins every library with `uv lock` and writes the package file `dist/<package>-<version>.fcon` (the wheel, `pylock.toml` and a manifest with the catalog; its checksum, the file's SHA-256, is shown), the wheel, and `dist/<package>-<version>.catalog.json` (the file `fcon catalog record` takes). Every library needs a wheel for Linux on x86-64 and on ARM. `--bundle` downloads those wheels from the lock's addresses, checks each hash, and puts them in the file, for a server that reaches no package index |

Every command takes `--json`. `fcon check --env` and the server commands are in `docs/server-commands.md`.

## A project's files

```
shop-flows/
  pyproject.toml          the package's name and version; pytest's pythonpath = ["src"]
  fcon.toml               in git: contract = 1, and [settings.<dataset or route>]
  fcon.local.toml         git-ignored: [settings.<dataset or route>] laid over fcon.toml, and [secrets]
  .gitignore              names fcon.local.toml
  conftest.py             pytest_plugins = ["fcon_sdk.testing.plugin"]
  src/shop_flows/         the package's code
  tests/                  its tests
```

A secret's value is never written in `fcon.toml`: `fcon check` fails on a `[secrets]` table
there, a value for a setting that is a `Secret`, and an address with a password. For a local run a
secret's value comes from the environment variable `FCON_SECRET_<NAME>` (the name upper-cased,
`-` as `_`), else from `fcon.local.toml`'s `[secrets]`.

A source or destination whose connector lets an operator choose how a side signs in, such as the
HTTP connector, signs in for a local run by its local settings: `sign_in`, `base_url` and what that
kind needs, under its `[settings.<dataset or route>]`, and its secrets as above. One that isn't
complete stops the run before any call (`sign-in-failed`), saying what is not set. An address must
start with https, unless `sign_in` is `none` or `FCON_SIGN_IN_ALLOW_HTTP` is `true`, for simulated
systems in development only.

## Approval in a flow

A route says what waits for a person (issue #171; the operator's side is in
`docs/server-commands.md` § Holds):

```python
from fcon_sdk import Approval, MassDelete, Review, Rule

prices = Route(Tills(), approval=Approval(
    rules={"price-moves": "price change > 30%", "no-free-items": Rule("price < 1.00", required=True)},
    mass_delete=MassDelete(number=50, required=True),
))

@prices.needs_approval(hold="delivery")
def clearance_items(change):
    return change.record is not None and change.record.get("clearance") is True
```

Each becomes a route setting an operator can change; one marked `required` can only be made
stricter. `fcon check` refuses a rule about a number (`change >`, `<`, `>`) on a field the
dataset's shape says is not a number (`rule-not-on-a-number`), and a rule it can't read (`bad-rule`,
`bad-approval-mode`, `bad-mass-delete`).

A route can also say how its changes are shown to the approver, with `review`:

```python
prices = Route(Tills(), review=Review(title="name", fields=("price", "vat_rate")))
```

`title` is the field a record is shown by, before its key; `fields` are those that matter most, shown
first, and what the biggest change is counted by. Both name fields of what the route sends, and both
may be left out: a record is then shown by its key, with every field that changes. Something that is
not a `Review` is refused (`bad-review`).

`fcon run`, a flow's test and `fcon data deliver` apply the same gate: what waits is in the result's
`holds(route)` (and `held` in the counts). A test decides it with the engine's
`approve(flow, route, *keys)` and `reject(flow, route, *keys, reason=...)`; the next run sends what
was approved, as it was shown. In a test an approval needs no reason, and the deletes the dataset's
`delete_cap` stopped can't be approved, as that limit is not the route's.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Fine: no finding is an error (warnings and notes included) |
| 1 | A finding is an error: the check, the run, the tests or the build failed; also a bug in `fcon`, said with its traceback |
| 2 | The command was used wrongly: a bad argument, no project here, a flow the project does not have, a file `fcon new` would overwrite, a template that is not installed |

## The JSON answer (schema 1)

With `--json` a command prints one JSON object on stdout and nothing else there (`fcon test`'s
pytest output goes to stderr). Later versions only add fields; a change that removes or renames
one raises `schema`.

| Field | In | Meaning |
|---|---|---|
| `schema` | every answer | `1` |
| `command` | every answer | `new`, `check`, `run`, `test` or `build` |
| `ok` | every answer | `true` when no finding is an error |
| `exit_code` | every answer | the command's exit code |
| `findings` | every answer | a list of findings, below |
| `package`, `files` | `new` | the project's package name; the files written, relative to the project |
| `package`, `version`, `flows`, `datasets`, `routes` | `check` | what the package declares, by local name |
| `flow`, `counts`, `routes` | `run` | `counts`: `read`, `added`, `changed`, `unchanged`, `deleted`, `set_aside`, `held`; each route: `name`, `received` (a number), `set_aside` (`key`, `reason`), `holds` (`key`, `op`, `reason`), `deliveries` (`state`, `reason`) |
| `tests` | `test` | `passed`, `failed`, `errors`, `skipped` |
| `files` | `build` | the wheel, the catalog file and the package file, relative to the project; empty when nothing was built |
| `package_file`, `checksum` | `build` | the package file, relative to the project, and its SHA-256 as 64 lower-case hex digits; only when it was built |

A finding:

```json
{"level": "error", "code": "dataset-without-key", "where": "dataset orders-sync-records",
 "message": "the dataset orders-sync-records has no key",
 "fix": "Name the field that identifies a record, such as key=\"order_id\"."}
```

- `level`: `error` (fails the command), `warning` (worth knowing), `info` (a note).
- `code`: the kind of finding, stable across versions: the flow library's error codes as they
  are (`dataset-without-key`, `import-failed`, `setting-wrong-type`, ...), and the commands' own
  (`no-project`, `no-such-flow`, `exists`, `no-such-template`, `path-outside`, `usage`, `bad-toml`, `bad-pyproject`,
  `contract-missing`, `literal-secret`, `local-file-not-ignored`, `settings-for-unknown-name`,
  `connector-without-settings`, `name-used-twice`, `no-such-parent-route`, `parent-cycle`,
  `personal-not-in-shape`, `personal-without-person-key`, `dataset-shared`,
  `cursor-misses-deletes`, `missing-records-kept`, `deletes-not-applied`, `read-failed`, `delivery-failed`, `set-aside`,
  `held`, `test-failed`, `no-tests`, `tests-did-not-run`, `pytest-missing`, `uv-missing`,
  `build-failed`, `lock-failed`, `lock-refused`, `package-file-refused`, `bundle-failed`).
  `missing-records-kept` is the HTTP connector's, a warning in place of `cursor-misses-deletes`: a
  record missing from the list is kept. It says what the flow can give so deletes are seen: the
  path of one record (`one=`), the mark of a deleted one (`deleted=`), or events for deleted records.
- `where`: the declaration, file or setting it is about (`dataset orders`, `fcon.toml [secrets]`,
  `route crm`, a test's `module::name`).
- `message`: what is wrong, a sentence without its full stop; `fix`: what to do. Neither ever
  holds a secret's value.

In text, each finding is printed through the error helper:

```
error: dataset orders-sync-records: the dataset orders-sync-records has no key [dataset-without-key].
  Name the field that identifies a record, such as key="order_id".
```
