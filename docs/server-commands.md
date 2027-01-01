# The server commands

The server commands reach an environment — one server with its own database, such as staging or
production — from the command line on any machine: a developer's, CI's or an AI agent's. They
never need the database's address and never sign in to the dashboard: they call the server's JSON
API with an API token. Design: OpenSpec change `server-commands` (issue #57), decisions 1 to 6;
ADR 0032. Publishing: OpenSpec change `package-registry` (issue #65); installing, withdrawing and
uninstalling: OpenSpec change `package-install` (issue #67); switching versions: OpenSpec change
`package-switch` (issue #68); ADR 0045.

| Command | What it does | Least role |
|---|---|---|
| `fcon status --env <name>` | The environment's name, whether it is protected, its live workers, and each flow in the code with its last run | viewer |
| `fcon runs --env <name> [--flow <name>] [--limit N]` | The latest runs, newest first (20 unless told, 1 to 100), each with its failed tasks | viewer |
| `fcon retry <task id> --env <name> [--reason <text>] [--on-switched-on-version]` | Queues a failed task to run again, at the row version just read; on the switched-on version when its own is no longer installed and the flag is given | operator |
| `fcon deliveries list <route> --env <name> [--state <state>]` | A route's deliveries, newest first, each followed by its error, its reason, or how far it is tried again | operator |
| `fcon deliveries set-aside <route> --env <name> [--state <state>]` | The records set aside on a route, newest first, with why | operator |
| `fcon deliveries show <delivery> --env <name>` | A delivery: its slice, version, route, state and why, and the later deliveries that may supersede it | operator |
| `fcon deliveries retry <delivery> --env <name> [--reason <text>]` | Tries a failed delivery again: its failed task queued again, else the delivery waits again with fresh tries | operator |
| `fcon deliveries skip <delivery> --reason <text> --env <name>` | Skips a waiting, held or failed delivery, or one tried again between its tries (refused while a try is sending); one that was tried is followed by a catch-up, which the answer names | operator |
| `fcon deliveries supersede <delivery> --by <later> --reason <text> --env <name>` | A failed delivery superseded by a later one of its slice that holds all of it | operator |
| `fcon deliveries send-again <route> <record> --env <name> [--reason <text>]` | An open set-aside record sent again, in a delivery of its own | operator |
| `fcon deliveries dismiss <route> <record> --reason <text> --env <name>` | An open set-aside record closed, saying why | operator |
| `fcon deliveries replay <delivery> --reason <text> --env <name>` | A new delivery of a delivery's kept version, for a destination that lost it (refused while a newer version of the slice is waiting, applying or applied); the answer names it | operator |
| `fcon deliveries reverse <delivery> --reason <text> --env <name>` | An applied delivery undone at its destination by its next try, on a route whose destination can undo it | operator |
| `fcon deliveries xref <route> <key> --env <name> [--set <id> --reason <text>]` | A record's id at the destination, with the delivery that set it; `--set` corrects it | operator |
| `fcon check --env <name>` | The offline check (`docs/project-commands.md`), then what only the environment knows | operator |
| `fcon publish <file> --env <name> [--install]` | Sends a package file (`fcon build`'s `dist/<package>-<version>.fcon`) to the environment's registry, which keeps it with every library its lock pins ([Publishing](#publishing-a-package-version)); with `--install`, installs it next | operator, or a publishing token |
| `fcon install <package> [<version>] [--trial] --env <name>` | Installs a published version, the newest not withdrawn when none is named ([Installing](#installing-withdrawing-and-uninstalling)) | operator |
| `fcon withdraw <package> <version> --env <name> [--reason <text>]` | Withdraws a version, so no install chooses or installs it | operator |
| `fcon uninstall <package> <version> --env <name> [--reason <text>]` | Uninstalls a version no unfinished work uses, keeping its history | operator |
| `fcon switch <package> <version> --env <name> [--reason <text>]` | Switches an installed version on, without a restart; `--cancel` ends a switch in progress or failed, `--restart` tries a failed one again ([Switching](#switching-versions)) | operator |
| `fcon packages --env <name>` | Each package's switched-on version, its checksum, and its switch in progress or failed | viewer |

Every command takes `--json`.

No `fcon data` command changes a delivery: `fcon data deliver`, `replay`, `reverse`, `dismiss` and
`xref` are gone (#209). Only workers deliver; every move of a delivery or a set-aside record goes
through the server with a token, above. `fcon data deliveries`, `follow`, `set-aside` and `waiting`
still read a development database.

## Tokens

An administrator makes tokens on the server's machine, as `fcon users` is run there: on the
database the server's settings name.

```
fcon tokens add ci --user build-bot --role operator [--personal-data] [--publish] [--expires-in-days 90]
fcon tokens list
fcon tokens revoke ci
```

- An administrator can do the same on the dashboard's API tokens page (ADR 0050).
- A token is `fcon_` and 43 URL-safe characters. `add` prints it once; the server keeps only its
  SHA-256, and `list` never shows it.
- A token belongs to a user (`--user`), and never acts above them. Give CI and agents users of
  their own (`fcon users add build-bot --role operator`). An unknown or disabled user is refused;
  `list` shows each token's user, and when it was last used, to the hour.
- Its role is viewer or operator. No token is an administrator's: administration is done
  on the server's machine or on the dashboard, never with a token. At each request the token acts
  with the lower of its own role and its user's role now: make the user a viewer (`fcon users
  set-role build-bot viewer`) and their operator's token can no longer retry.
- While its user is disabled (`fcon users disable build-bot`), a token is refused like an unknown
  one; enabling the user brings it back, unless it was revoked or has expired. Users are never
  removed, only disabled.
- `--personal-data` grants it personal data unmasked, and only when its user has that grant too:
  without both, `fcon holds show` gives keys and rules only. `fcon query` (issue 83) will use it too.
- A person's two rights besides the role, to decide holds (`--approver`, from an operator up) and to
  see personal data, are given with `fcon users add` or changed later with `fcon users set-grants
  <name> [--approver yes|no] [--personal-data yes|no]`, which shows them when neither is given;
  `fcon users list` shows them under HOLDS and PERSONAL DATA. They apply from the person's next
  request.
- A person who lost their password gets one from an administrator: `fcon users reset-password
  <name>` on the server's machine (asked twice on a terminal, else one line of stdin), or "Reset the
  password" on their page under Administration, Users. It works for one sign-in, then they choose
  their own; every session of theirs ends at once, and their tokens keep working. An administrator
  with no other administrator uses the command, as the first administrator is made there.
- It lasts 90 days unless told, at most 365. `revoke` stops it at once. Making and revoking are
  in the audit log; the token's actions are recorded as `token:<id>`.
- `--publish` makes a token that may only publish package versions, for CI: every other route
  refuses it, saying the token may only publish, so a leaked one can't change what runs or read
  any data. It is an operator's, for a user who is an operator or above; below that it is refused, saying a token that may only publish needs an operator. `list` shows each
  token's scope: `all` or `publish only`.
- A token lives in one server's database, so it works only in that environment. Its name is 1 to
  64 of `a-z`, `0-9`, `.`, `_` and `-`, unique in the tenant, revoked or not.

- There is no developer role (ADR 0052): `--role developer` is refused, saying to give the operator
  role. A developer who needs a team's **test** server gets the operator role there, which lets them
  publish, install, switch, set connections, run flows and check a project against it. A
  **production** server gives a developer nothing: they hand the built file to its administrator.
  Users and tokens that had the developer role became operators' at the upgrade; the audit log
  lists each one, changed by `system:migration`.

## Naming an environment

`--env <name>` takes letters, digits, `-` and `_`. The command line looks for:

| What | Variable |
|---|---|
| The address | `FCON_ENV_<NAME>_URL` |
| The token | `FCON_ENV_<NAME>_TOKEN` |

`<NAME>` is the name upper-cased, `-` as `_`: `--env eu-staging` reads `FCON_ENV_EU_STAGING_URL`. Each
comes from the environment, else from the `.env` file of the folder the command runs in. A project from
`fcon new` has a `.env.example` to copy, and git ignores its `.env`. A token of the environment
is never sent to an address of the file.

```sh
# .env
FCON_ENV_STAGING_URL=https://staging.example.com
FCON_ENV_STAGING_TOKEN=fcon_...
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
- An operator or an administrator can publish the same file on the dashboard instead: **Packages**,
  **Publish a package**, with **Install it now** for `--install`. The checks, the limits and the
  audit record are the same (the owner, 25-Dec-2026, #189). A server receives two such files at a
  time, and ends one that sends nothing for a minute or takes over an hour.
- Publishing needs no reason in a protected environment: a published version changes nothing
  that runs. Every publish and refusal is in the audit log, with the token or user that sent it.

## Installing, withdrawing and uninstalling

```
fcon install shop-flows 1.3 --env staging     # or: fcon install shop-flows --env staging
fcon withdraw shop-flows 1.4 --env production --reason "orders lost their totals"
fcon uninstall shop-flows 1.2 --env production --reason "replaced by 1.3"
```

- `fcon install` posts to `POST /api/v1/packages/<package>/install`. Without a version the
  server chooses the newest published version not withdrawn, by Python's version order (PEP 440);
  a trial version (`1.4rc1`, `1.4.dev2`) only when named, or with `--trial`. A worker builds the
  version's environment from the registry alone and loads its code in a process of its own; the
  server checks what it declares and records it in the catalog, every new flow switched off.
- It waits while the server does (up to 45 seconds) and says where the version stands:

  ```
  chose shop-flows 1.3, the newest not withdrawn, checksum 4f1c...e2, published by token:5
  installed shop-flows 1.3
  ```

  or `installed shop-flows 1.3, checksum 4f1c...e2, published by token:5` when the version was
  named; `shop-flows 1.3 is already installed, checksum 4f1c...e2`; `installing shop-flows 1.3:
  waiting for a worker` when no worker is running (the install starts once one does); or
  `shop-flows 1.3 is still installing: run fcon install shop-flows 1.3 --env staging again to see
  its state`. Each ends with exit code 0. Running the command again queues nothing new.
- A version refused prints its check, what is wrong and the fix, exit code 2: `install-load`
  (the code failed when it was imported, its process crashed three times, or what it declares is
  wrong) or `install-environment` (a file or library missing from the registry or not matching
  its hash, or no wheel of a library for the worker's machine). A refused version can be
  installed again, once the cause is fixed elsewhere; most often a new version is published.
- `fcon withdraw` posts to `.../<version>/withdraw`: no install chooses or installs the version.
  Its file is removed, its entry kept, unless it is installed, when it stays installed. It
  says `withdrew shop-flows 1.4: its file is removed` (with the library wheels no kept version
  uses, removed with it), `withdrew shop-flows 1.4: it stays installed, and no install chooses
  it`, or `shop-flows 1.4 is already withdrawn`.
- `fcon uninstall` posts to `.../<version>/uninstall`. It is refused while a task of the version
  is queued, claimed or waiting (`uninstall-in-use`, naming how many), or while the version is
  being installed. Workers then remove its environments; its catalog, runs, data and audit stay,
  and it can be installed again unless it is withdrawn, whose file then goes.
- Withdraw and uninstall need a reason in a protected environment; installing needs none, since
  every new flow starts switched off. Each, and each refusal, is in the audit log.
- `fcon publish --install` publishes, then installs the version published. A token that may only
  publish gets the publish's answer and a last line saying installing needs an operator, exit
  code 0.

## Switching versions

```
fcon switch shop-flows 1.3 --env production --reason "1.3 fixes the order totals"
fcon switch shop-flows --cancel --env production --reason "1.3 can't start here"
fcon switch shop-flows --restart --env production --reason "a worker added"
fcon packages --env production
```

- `fcon switch` posts to `POST /api/v1/packages/<package>/switch`. The server checks the version
  before anything changes: it is installed and not withdrawn; a version older than the one
  switched on has served here before; each connection its flows, datasets and routes use has
  every secret and every required setting (for a side whose operator chooses how it signs in,
  the choice itself, `read.sign_in`, among the kinds the version offers, and what the chosen kind
  needs, each secret set for the side's address); no flow that is on waits for the data of a flow that
  would be off or gone, in either direction across packages. The version switched on serves
  until a worker has started the new one, then the first worker that has switches it on. Runs
  started keep their version; each flow keeps its on or off switch, a new flow starts off, and
  the queued work of a flow the new version no longer has is cancelled.
- It says where the switch stands, exit code 0:

  ```
  switching shop-flows from 1.2 to 1.3: 1.2 serves until a worker has started 1.3; fcon packages --env production shows it
  ```

  or `switching shop-flows from 1.2 to 1.3: waiting for a worker` when no worker is running,
  `switching shop-flows to 1.3: ...` when no version was on yet, `shop-flows 1.3 is already
  switched on`, and for `--cancel` `cancelled the switch of shop-flows: 1.2 stays switched on`.
  Switching to the version switched on cancels a switch in progress.
  Switching to the version already on its way changes nothing, its failed starts still counted.
- A refusal prints the check, what is wrong and the fix, exit code 2: `switch-not-ready` (not
  installed, withdrawn, older and never served here, a secret or setting with no value, or a
  flow waiting for an off one), `switch-not-found`, `switch-no-switch` (a cancel with none in
  progress) or `switch-not-failed` (a restart of one that has not failed). A version or one of
  `--cancel` and `--restart` is needed: given none or two, the command says so (`switch-asked-wrongly`).
- Each worker tries to start the version when it has a free host slot, or an idle one it can
  free; a failed start is counted with its error, and each worker waits 1, 2, 4, 8, then 10
  minutes before trying again. After 10 failed starts in total the switch has failed and the
  version before it stays on, until `--restart` or `--cancel`.
- `fcon packages` lists each package:

  ```
  PACKAGE     SWITCHED ON  CHECKSUM     STATE
  shop-flows  1.2          4f1c...e2    switching to 1.3
  till-flows  2.0          9a0b...17    failed to switch to 2.1: its code crashed when it was imported: ...
  ```

  `running a withdrawn version` flags a switched-on version that was withdrawn; `no packages
  published.` when there are none. Withdrawing the switched-on version is allowed and says so;
  uninstalling it is refused (`uninstall-switched-on`), as is a switch to an uninstalled one.
- A switch, cancel and restart need a reason in a protected environment. Each, and each refusal,
  is in the audit log.
- `fcon retry <task id> --on-switched-on-version` retries a task whose version is no longer
  installed on the version switched on instead (`the <kind> task <id> is queued to run again,
  on the switched-on version.`); without the flag it is refused (`retry-not-installed`).

## The registry's indexes and limits

An administrator sets, on the server's machine as `fcon tokens` is run there, the package indexes
a publish fetches libraries from and the registry's limits; the dashboard's Registry page does the
same. Every change is in the audit log.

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

## Changing the key of the stored secrets

An administrator runs it on the server's machine, with the server's own settings, after giving
the server a new `FCON_ENCRYPTION_KEY` and the old one as `FCON_ENCRYPTION_KEY_PREVIOUS`; the
steps are in the [runbook](runbook.md#changing-the-key-secrets-are-encrypted-with).

```
fcon secrets reseal --by ann@example.com [--reason "a colleague left"]
```

- It encrypts again, under the current key, every connection secret, OAuth2 token and package
  index's password still under the previous one, while the server and the workers run. A value
  replaced meanwhile is kept. Stopped half way, run it again: it goes on with the rest.
- It says how many it encrypted again, names each secret that neither key opens with what to do,
  and says whether `FCON_ENCRYPTION_KEY_PREVIOUS` can be removed. It never shows a secret or a key.
- It ends with 0 when nothing is left to do, 1 when the previous key is still needed or a secret
  must be set again, 2 when it could not run.
- `--by` is your own user name, an active administrator's. The audit log has one record of the
  run, by that person, with the counts; its reason names the command, then the reason given:
  "fcon secrets reseal: a colleague left". The command takes the name as given: it can't check who
  is typing, as whoever has the server's shell already has its database.

## Holds: what waits for approval

A route's approval gate sends normal changes at once and keeps unusual ones waiting for a person
(issue #171). A hold is what waits: some records of a delivery, a group of them, or a whole
delivery. Deciding needs the approver right on the user and on the token. The dashboard's Holds
pages show and decide the same holds.

```
fcon holds --env <name> [--from <place>]                  a page of the holds, waiting ones first
fcon holds show <hold> --env <name> [--by reason|field] [--from <place>]
                                                          a page of what the hold would change
fcon holds approve <hold> --env <name> [<part>] [--as-shown <row version>] [--reason <text>]
fcon holds reject <hold> --env <name> [<part>] [--as-shown <row version>] --reason <text>

<part>: [--rule <name>] [--group <group>] [--key <key>]... [--kind changes] [--kind deletes]
```

- The list gives 25 holds a page: those that wait, oldest first, then those decided, newest first.
  A longer list ends with the command for its next page, `--from <place>`; with `--json`, the
  holds are `holds` and the place is `next`, null on the last page.
- The list says how a hold decided in parts ended, such as `decided in parts: 2 approved, 1
  rejected`, and names the group of a hold of one group (`GROUP`), so two holds of one slice can be
  told apart: `department dairy`, or `department 2` without the personal-data right.
- `show` lists each waiting change: its key, the change, what the destination has now (`THERE NOW`)
  and how that is known (`current_is`: `read` from the destination, `last sent` by this route, or
  `not known`), what would be sent (`WOULD BE`), how many later changes wait behind it, the rule
  that holds it and why. A token or user without the personal-data right sees keys and rules only:
  no values, and `why` is the rule's own text, such as `price change > 30%`.
- `show` gives 200 changes a page. A longer hold ends with the command for its next page,
  `--from <place>`; with `--json`, the place is `hold.next`, null on the last page.
- Every page says how much the whole hold holds: its changes in all, how many are new, updates and
  deletes, and on how many pages (`hold.totals` with `--json`). A decision covers every page, the
  ones not opened too, so its confirmation says the same totals (`hold.totals` of the answer), and
  so does its audit record (`decided_totals` of the hold). A change is new where the destination
  lacks the record as far as known.
- `show --by reason` also lists the rules with how many changes and deletes each holds, and `show
  --by field` the groups of the route's `approval-group` field, each named as `--group` takes it: by
  one of its changes, not by its value. A hold of more than 5,000 changes is not grouped by field.
- `show` ends with the commands that decide the hold as it was shown: `--as-shown <row version>`.
  With it, a hold that changed since (a change joined it while its delivery was still judged) is
  refused as changed, and nothing is decided. Without it, what waits now is decided.
- `--rule` decides only what that rule holds (`--rule -`, what no rule holds), `--group` only that
  group, `--key`, given once or more, only those records, and `--kind` only the deletes or only the
  other changes; together, what fits them all. Without any, all of the hold. A hold of a whole
  delivery is decided whole.
- Deletes and other changes are not approved together unless the command says so: an approval that
  covers both is refused (`mixed-approval`) until it names `--kind changes`, `--kind deletes`, or
  both. With `--as-shown` both are meant, since `show` gave how many deletes there are.
- A reason is needed to reject, to approve a delete or anything the mass-delete guard held (a
  slice's replacement included), and for every decision in a protected environment.
- An approval sends what was shown, as it was kept, not the source's newer value. Just before the
  write the destination is read again, where it can be: a value changed since waits again, with
  the new value and the reason "changed at the destination since it was approved"; one already as
  it would be is recorded as already current and not sent. A rejected record is set aside; sent
  again, it waits again.

The route's settings decide what waits (`fcon settings set <route> <setting> <value>`):

| Setting | Values | Default |
|---|---|---|
| `approval` | `exceptions` (what a rule or the mass-delete guard matches), `every-record`, `every-delivery`, `by-group`, `never`, `watch` (count matches, hold nothing) | `exceptions` |
| `approval-group` | `slice`, or a field's name of at most 100 characters | `slice` |
| `mass-delete-number`, `mass-delete-share` | a count, a share such as `10%`, or `none` | 100, 10% |
| `mass-delete-when` | `either` limit, or `both` | `either` |
| `mass-delete-least` | fewer deletes than this never count | 10 |
| `approval-rule.<name>` | one rule: `price change > 30%`, `price change > 5.00`, `price < 1.00`, `price > 9999`, `unit changes`, `any new`, `any update`, `any delete`, `flow code` (the flow's own precondition), or `off`; each may end `, hold group` or `, hold delivery` | none |
| `hold-alert-after` | how long a hold waits before it is marked waiting too long | `1d` |

A setting's value has at most 300 characters.

**A route with no approval setting now holds a mass delete**: the default `exceptions` mode
has the mass-delete guard. Set `approval` to `never` to send everything, as before. A rule or a
limit the flow requires can only be made stricter, never looser, and the stricter of the flow's
and the operator's applies. A route that replaces whole slices waits whole whatever matches:
leaving a held record out of a slice's replacement would delete it at the destination.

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
| 2 | A problem a person fixes: a bad argument, no address or token, an address not https, the server out of reach or silent, the token not valid, a role too low, no reason in a protected environment, a task changed or not retryable, a package file or publish refused, a version refused by its install or a withdraw, uninstall or switch refused, a retry of a version no longer installed |

## The JSON answer (schema 1)

With `--json` a command prints one JSON object on stdout, in the project commands' form
(`docs/project-commands.md`): `schema`, `command`, `ok`, `exit_code` and `findings`, then the
command's own fields. Later versions only add fields. A problem is one finding, `level` `error`,
its `where` `environment <name>`, and the `code` below or the server's own. A command that stopped also
gives `error`: `{"what", "do"}`, what is wrong and what to do. A command that is neither a project
nor a server command, such as `fcon workers`, answers a problem with only `{"error": {"what", "do"}}`.

| Field | In | Meaning |
|---|---|---|
| `environment`, `protected`, `live_workers` | `status` | the server's environment name (`FCON_ENVIRONMENT`), whether it is protected, how many workers were heard from in the last 30 seconds |
| `flows` | `status` | each flow in the code, by name: `name`, `last_run_state` (`queued`, `running`, `succeeded`, `failed`, `cancelled`, `skipped`, or `null` before its first run), `last_run_at` (ISO 8601, or `null`) |
| `runs` | `runs` | newest first: `id`, `flow`, `state`, `started_by`, `created_at`, `failed_tasks` (`id`, `kind`, `row_version`) |
| `task` | `retry` | the task as it is now: `id`, `kind`, `state` (`queued`), `row_version`, `flow` |
| `environment` | `check --env` | the name given to `--env`, beside the fields `fcon check` gives |
| `package`, `version`, `checksum`, `already` | `publish` | the version kept, its file's SHA-256, and whether it was published already |
| `libraries` | `publish` | each library kept for the version: `name`, `version`, `filename` (its wheel), `source` (`fetched`, `bundled` or `kept`) |
| `package`, `version`, `checksum`, `published_by`, `state`, `chosen`, `already`, `waiting_for_worker`, `refusal` | `install` | the version, its file's SHA-256, who published it, `installing`, `installed` or `refused`, whether it was chosen as the newest, installed already, or waits for a worker; a refusal's `check`, `problem` and `fix` |
| `package`, `version`, `checksum`, `file_removed`, `already`, `libraries_removed` | `withdraw`, `uninstall` | the version, whether its file's bytes went, whether it was withdrawn already, how many unused library wheels went with it |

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
| `POST /api/v1/flows/<flow>/runs` | `{"reason": "..."}`, the reason required in a protected environment | 201 and `{"runs": ["<id>", ...]}`: a run started now, as the dashboard's Run now does; one per row for a flow over a table of slices. An operator's; 404 (`no-such-flow`) for a flow the environment does not have |
| `GET /api/v1/runs/<id>` | | an operator's: the run with its `state`, `counts`, records `set_aside_at_read`, `failed` work, work being `tried_again` with its last error, `is_over` (it ended and none of its deliveries can still move by itself) and `routes`, each with what it `received`, its `deliveries`, `set_aside` records, `holds` (changes that wait, with what each `waits_for`: `approval`, `earlier` or `parent`), all there are on the route, each with `is_of_run`; and `others`, its unfinished deliveries of other runs and those that gave a route new in the run's version its whole state (`first_received` records), with `is_others_moving` when one of them, listed or not, can still move by itself; at most 50 of each beside how many there are |
| `GET /api/v1/tasks/<id>` | | the task |
| `POST /api/v1/tasks/<id>/retry` | `{"row_version": N, "reason": "...", "on_switched_on_version": false}` | the task, queued |
| `GET /api/v1/routes/<route>/deliveries?state=<state>&before=<older>` | | `{"deliveries": [...], "older": "..." or null}`, a page, newest first; each with `retrying` (`tries`, `of`, `error`, `next_try_at`) while it is tried again |
| `GET /api/v1/deliveries/<id>` | | the delivery, with its `row_version`, `attempts`, `retrying`, `later` (what may supersede it) and `caught_up_by` |
| `POST /api/v1/deliveries/<id>/retry` | `{"row_version": N, "reason": "..."}` | the delivery |
| `POST /api/v1/deliveries/<id>/skip` | `{"row_version": N, "reason": "..."}`, the reason required | `{"delivery": {...}, "catch_up": "<id>" or null}` |
| `POST /api/v1/deliveries/<id>/supersede` | `{"row_version": N, "by": "<later delivery>", "reason": "..."}`, the reason required | the delivery |
| `POST /api/v1/deliveries/<id>/replay` | `{"row_version": N, "reason": "..."}`, the reason required | `{"delivery": {...}, "replay": "<id>"}` |
| `POST /api/v1/deliveries/<id>/reverse` | `{"row_version": N, "reason": "..."}`, the reason required | the delivery |
| `GET /api/v1/routes/<route>/cross-references?key=<key>` | | `{"id", "key", "dest_id", "delivery_id", "row_version"}`; 404 when the route holds no id of the key. The key goes in the query, as it may hold a `/` |
| `POST /api/v1/routes/<route>/cross-references` | `{"key": "...", "id": "<as read>", "dest_id": "...", "row_version": N, "reason": "..."}`, the reason required | the same, as it is now; 409 when the row read is no longer the route's reference of the key, or is at another version |
| `GET /api/v1/routes/<route>/set-aside?state=<state>&before=<older>` | | `{"records": [...], "older": "..." or null}`, a page, newest first |
| `POST /api/v1/routes/<route>/set-aside/<id>/send-again` | `{"row_version": N, "reason": "..."}` | `{"record": "<id>", "state": "retrying"}` |
| `POST /api/v1/routes/<route>/set-aside/<id>/dismiss` | `{"row_version": N, "reason": "..."}`, the reason required | `{"record": "<id>", "state": "dismissed"}` |
| `GET /api/v1/holds` | | `{"holds": [...]}`, waiting ones first, each with its `group` and with how much was `decided` so far (`approved`, `rejected`), null where it has none or it is not known |
| `GET /api/v1/holds/<id>?from=<place>&by=<reason or field>` | | `{"hold": {...}}`, a page of its changes, its `totals`, and its `groups` when asked |
| `POST /api/v1/holds/<id>/approve`, `.../reject` | `{"row_version": N, "reason": "...", "rule": "...", "group": "...", "keys": [...], "kinds": ["changes", "deletes"]}`, the part's fields each optional | what was decided |
| `GET /api/v1/budgets` | | `{"budgets": [...]}`, each with its `name`, its limits, `is_named_in_code` and the calls used in each of its `windows` |
| `POST /api/v1/budgets/<name>` | `{"per_second": N, "per_minute": N, "per_hour": N, "per_day": N, "reserved_percent": N, "reason": "..."}`, each limit optional: one left out stays as it is | the budget |
| `POST /api/v1/budgets/<name>/clear` | `{"reason": "..."}` | the budget, with no limit |
| `POST /api/v1/datasets/<name>/syncs` | `{"ids": ["..."], "force": false, "routes": ["..."], "id": "<UUID>", "reason": "..."}`: at most 100 ids; `force` sends them again even unchanged, and needs the reason; `routes` counts only with `force`, and is every route when left out; `id`, optional, makes asking twice safe | 201 and `{"id": "...", "url": "..."}`, the address of its answers; 200 for an `id` sent before |
| `GET /api/v1/datasets/<name>/syncs/<id>` | | the sync: how it was asked, how many ids are `answered` `of` all, and `answers`, each id's with each route's state |
| `POST /api/v1/check` | `{"catalog": {...}, "settings": {"<full name>": ["<setting>", ...]}}` | `{"findings": [...]}` |
| `PUT /api/v1/packages/<package>/<version>` | the package file, with `Content-Length` and `X-Fcon-Checksum` (its SHA-256, 64 lower-case hex digits) | the `publish` fields above |
| `POST /api/v1/packages/<package>/install` | `{"version": "1.3" or null, "trial": false}` | the `install` fields above, once installed or refused, or after 45 seconds |
| `POST /api/v1/packages/<package>/<version>/withdraw` | `{"reason": "..."}` | the `withdraw` fields above |
| `POST /api/v1/packages/<package>/<version>/uninstall` | `{"reason": "..."}` | the `uninstall` fields above |
| `GET /api/v1/packages` | | `{"packages": [...]}`, each with `package`, `live`, `checksum`, `target`, `state`, `failed_starts`, `last_error`, `live_withdrawn` |
| `POST /api/v1/packages/<package>/switch` | `{"version": "1.3"}`, `{"cancel": true}` or `{"restart": true}`, with `"reason"` | the package as listed, with `already` and `waiting_for_worker` |

A refusal is `{"error": {"code", "message", "fix"}}`:

| Status | Code | When |
|---|---|---|
| 400 | `upload-cut-off` | the publish's body ended before its length: publish again |
| 401 | `token-not-valid` | no live token |
| 403 | `not-allowed` | the token's role is below the action's (the refusal is audited), or a token that may only publish asked for anything else |
| 404 | `not-found` | no task of the tenant has the id |
| 404 | `install-not-found`, `withdraw-not-found`, `uninstall-not-found` | no published version of that package and number |
| 409 | `changed-by-someone-else` | the task is no longer at the row version sent |
| 409 | `move-refused` | the ledger refuses the delivery's or set-aside record's move, saying why (not in a state it moves from, or a later delivery that holds only changes) |
| 409 | `not-retryable` | only a failed deliver task, or a failed seal task of a day's run still open, is retried; a failed run is started again |
| 409 | `publish-version` | the version is published already with another checksum |
| 409 | `install-withdrawn`, `<command>-installing`, `uninstall-not-installed`, `uninstall-in-use` | the version is withdrawn, being installed, not installed, or used by unfinished work |
| 409 | `uninstall-switched-on`, `switch-not-ready`, `switch-no-switch`, `switch-not-failed` | the version is switched on; it fails a switch-on check; no switch to cancel; no failed switch to restart |
| 404 | `nothing-waits` | nothing in the hold waits of the part named |
| 409 | `hold-decided` | the hold was decided already |
| 404 | `switch-not-found` | no published version, or package, of that name |
| 409 | `retry-not-installed` | the task's version is no longer installed, and `on_switched_on_version` was not asked |
| 411 | `length-required` | a publish without `Content-Length` |
| 413 | `body-too-large` | a JSON body is over 1 MB |
| 413 | `publish-size`, `publish-quota` | the file is over the file cap, or the registry's quota is used up |
| 422 | `needs-a-reason` | a change in a protected environment without a reason; a skip, supersede or dismiss without one, in any environment |
| 422 | `mixed-approval` | an approval covers deletes and other changes without naming both `kinds` |
| 422 | `decided-whole` | a part named of a hold of a whole delivery |
| 422 | `bad-request` | a parameter or body not of the form above |
| 422 | `publish-checksum`, `publish-description`, `publish-contract`, `publish-lock`, `publish-file` | the publish's check of that name refused the file |
| 429 | `publish-rate` | the token or user has published as many versions in the last hour as it may |
| 502 | `publish-index` | a package index could not be reached for a library |
| 503 | `database-unavailable` | the server cannot reach its database |

There are no API description pages, no CORS headers and no cookies; a change sent from another
site's page (its `Origin` not the server's) is refused.
