# Runbook

What an operator looks at, and what to do, when something is wrong. Written for someone who did
not build the feature. A change that adds an alert adds its entry here (`change-modes`
§ Definition of Done).

## How to look

- **Is it running?** `/healthz` answers while the server process runs.
- **Is it ready?** `/readyz` answers `{"status": "ready", ...}` (200) when the server can also
  use the database; otherwise `{"status": "not ready", ...}` (503), and the host stops sending it
  traffic. It never says why, since anyone can ask: the cause is in the server's log.
- **The database's upgrades:** `fcon db status` lists the upgrades applied, with when they ran,
  and those waiting; it changes nothing. `fcon db upgrade` applies the waiting ones.
- **Logs:** one JSON object per line, each with the `tenant` and a `request_id`; follow one
  request by its id. A password, a session id or a form token never appears in a log line, nor the
  part of an address after its `?`.
- **On the dashboard:** the overview's "Needs a look" counts failed deliveries, records set aside,
  holds and flows that wait. Routes, Holds and Data show each; Administration has the audit log.

## Procedures for the common troubles

Six step-by-step procedures (R15.12). Each says what you see, why it happens, what to do, and how
to check it worked, and links to the entries below for the details. The commands are written for
one machine with `deploy/compose.yaml`. A `fcon` command with `--env <name>` runs from your own
machine, with an operator's token; one without runs in the server's container, as
`docker compose -f deploy/compose.yaml exec server fcon ...`.

### Failed deliveries

- **What you see:** the overview's "Needs a look" counts failed deliveries. A route's page shows
  them under "Failed deliveries by error": one line per error, with how many deliveries and the
  newest. Many deliveries with one error, often a timeout or a refused connection, mean the
  destination itself is down.
- **Why:** a delivery that meets an error that may pass (a timeout, too many requests, a 5xx) is
  tried again: 6 tries over about 30 minutes, with waits of about 1, 2, 4, 8 and 15 minutes, or
  longer when the destination asks (up to 15 minutes). After the last try, or at once for a lasting
  error, it fails. A failed delivery stops its slice on that route: the later deliveries of that
  slice wait behind it. Other slices and other routes go on.
- **What to do, for one:** open the delivery from the route's page; its attempts say what went
  wrong. Fix the cause (a password, a missing field at the destination), then press Retry. More
  ways, and when to skip or supersede instead, are in
  [A route is stuck behind a failed delivery](#a-route-is-stuck-behind-a-failed-delivery).
- **What to do, for many with the same error:** fix the cause once, then retry each failed
  delivery. Only the failed ones need it: those waiting behind them follow by themselves. With
  many, a loop does it:

  ```sh
  docker compose -f deploy/compose.yaml exec -T server fcon data deliveries <route> --json \
    | python3 -c 'import json, sys; [print(d["id"]) for d in json.load(sys.stdin)["deliveries"] if d["state"] == "failed"]' \
    | while read -r id; do docker compose -f deploy/compose.yaml exec -T server fcon data retry "$id"; done
  ```

  Each retry prints `delivery <id> waits again`.
- **What to do, for a destination down for hours:** pause the route on its page ("Pause for": 1
  hour, 4 hours, 1 day or 7 days). While it is paused its deliveries wait and spend no tries, and
  reads go on, so nothing is lost. When the destination is back, press Resume (or let the pause
  end), then retry the deliveries that failed before the pause, as above.
- **Check it worked:** the route's page no longer shows the error under "Failed deliveries by
  error", and `fcon data deliveries <route>` lists the retried deliveries as `applying`, then
  `applied`. A delivery that fails again after a retry, with an error that names the product
  rather than the destination, goes to the developers with its attempts.

### A budget used up

- **What you see:** reads, deliveries or fetches stop without failing. The run's page and
  `fcon runs --env <name>` say "waiting for budget shop-api until 2026-12-22 00:00:00 UTC" (the
  end of the full window, in UTC). The dashboard's Budgets page, and `fcon budgets --env <name>`,
  show the calls used in each window beside its limit.
- **Why:** a budget limits how many calls work makes to another system, so that system never
  refuses or blocks it. When a window of the budget is full, the work that names it waits for the
  window to end. It spends none of its tries while it waits. What waits: every read, delivery and
  fetch of a dataset or route that names the budget. Other work goes on.
- **What to do:** usually nothing: it carries on by itself when the window ends (a day's limit at
  00:00 UTC, a minute's within seconds). To release it now, raise the limit, but only to what the
  other system allows:
  `fcon budgets set shop-api --per-day 200 --reason "the shop raised our plan" --env <name>`, or
  remove the limits with `fcon budgets clear shop-api --env <name>`. Waiting work is queued at once.
  When urgent work is starved by other work, give the budget a reserved share and the urgent flow
  or route high priority: [Work waits for a budget](#work-waits-for-a-budget).
- **Work that fails instead of waiting:** work that could never fit the budget fails, saying so;
  [Work fails as never fitting its budget](#work-fails-as-never-fitting-its-budget) says what each
  message means and what to raise.
- **Check it worked:** `fcon budgets --env <name>` shows the new limit and the calls in use; the
  run's page no longer says "waiting for budget", and its tasks go on.

### Database growth

- **What you see:** the database's disk fills up, or the host warns about its size. Its size, in
  `psql`: `SELECT pg_size_pretty(pg_database_size(current_database()));`.
- **Why:** nothing is deleted by age yet. The keeping times are settings already (`keep-records`,
  `keep-versions` and `keep-events` on a dataset; `keep-deliveries` and `keep-answers` on a route;
  `keep-logs` on a flow; 180 days each by default), but no data expires until retention is built
  (#126, R15.4). Until then the database only grows. What grows fastest:
  - `record_block`: the records each read stores. It is split by UTC day (`record_block_20261228`,
    and so on); each upgrade makes the days through 90 ahead, so 91 small empty tables are normal.
  - `delivery_answer`: what destinations answered, also split by day.
  - `inbox_event`: pushed events and webhooks, also split by day.
  - `task_log_line`: the tasks' log lines.
  - `delivery` and `delivery_attempt`: the delivery history.
  - `audit`: the audit log, split by month (`audit_2026_12`).
- **Find the big tables**, in `psql` on the product's database (the day and month tables are added
  up under their table's name):

  ```sql
  SELECT coalesce(parent.relname, c.relname) AS table_name,
         pg_size_pretty(sum(pg_total_relation_size(c.oid))) AS size
  FROM pg_class c
  JOIN pg_namespace n ON n.oid = c.relnamespace
  LEFT JOIN pg_inherits i ON i.inhrelid = c.oid
  LEFT JOIN pg_class parent ON parent.oid = i.inhparent
  WHERE n.nspname = 'fcon' AND c.relkind = 'r'
  GROUP BY 1
  ORDER BY sum(pg_total_relation_size(c.oid)) DESC
  LIMIT 10;
  ```

- **What to do:**
  1. Give the database more disk. Note the size each week, so you see the trend before it is
     full.
  2. Look for a flow that stores more than it needs: a schedule much more frequent than its data
     changes, a flow whose task logs are very chatty, or a webhook sending far more events than
     expected. Ask its developer to change it; meanwhile its flow can be switched off with
     `fcon settings set <flow> on off --reason "..."`.
  3. Never delete rows by hand. Waiting deliveries, holds, replays and reverses read the old data,
     and the audit log only takes additions. A table emptied by hand breaks them in ways that are
     hard to see.
- **Check it worked:** the size, run again a week later, grows more slowly; the host's warning is
  gone.

### A restore

- **When:** a mistake changed or deleted data, or the database server is lost.
- **What to do:** follow [Backups and a restore to a point in time](#backups-and-a-restore-to-a-point-in-time):
  [Restoring to a point in time](#restoring-to-a-point-in-time) gives the steps, from finding the
  time just before the mistake to switching the site over, and
  [Deliveries sent after the restore point](#deliveries-sent-after-the-restore-point) what to do
  about the destinations. The restored database needs the same `FCON_ENCRYPTION_KEY` as before.
- **Check it worked:** step 4 of that guide (`fcon db status`, `/readyz`, the data the mistake
  changed is back); [the restore drill](#the-restore-drill) rehearses it all.

### An upgrade

- **What you see:** a new release on the project's GitHub releases page, tagged like `v1.2.0`.
  Its notes say what is new, and what you must do, if anything.
- **Why it is safe:** an upgrade of the database only adds (tables, optional columns). So the old
  version keeps working on the upgraded database, both while the upgrade runs and after going
  back.
- **What to do:**
  1. Read the release notes, and the release's own steps if it has any.
  2. Check the backups work ([Backing up](#backing-up)): with your own, `pg_stat_archiver` shows WAL being
     archived; note the time in UTC, in case you need to go back to before the upgrade.
  3. Fetch the release: `git fetch --tags`, then `git checkout v1.2.0` in the checkout.
  4. Build it: `docker compose -f deploy/compose.yaml build`.
  5. See which upgrades wait, with the new image:
     `docker compose -f deploy/compose.yaml run --rm migrate db status`. It changes nothing.
  6. Upgrade and start: if the list shows `20261226T1800Z_newest_version_wins` waiting, follow
     [The upgrade that stops the workers first](deploy.md#the-upgrade-that-stops-the-workers-first);
     otherwise [A new version](deploy.md#a-new-version), from its third command:
     `docker compose -f deploy/compose.yaml run --rm migrate`, then
     `docker compose -f deploy/compose.yaml up -d`. The old version serves until the last one.
- **Check it worked:** the upgrade printed `the database is up to date: N upgrades applied.`
  (or `the database was already up to date.`); `fcon db status` ends with `0 waiting.`;
  `https://connect.example.com/readyz` answers `ready`; `fcon workers` shows the workers live.
- **Going back:** check out the previous release, build and start it:
  `git checkout v1.1.0`, `docker compose -f deploy/compose.yaml build`,
  `docker compose -f deploy/compose.yaml up -d`. The database is not changed back: `fcon db
  status` lists the new upgrades as `newer`, and the old version ignores what they added. A few
  changes need a step of their own when going back; the release notes say so, and this runbook
  has them: after the newest-version upgrade (the deploy guide's section above), and after the
  approval gate's rules ([Changes wait for approval](#changes-wait-for-approval)). When a
  release damaged data, going back is a restore to before the upgrade (A restore, above).

### Changing a secret

- **When:** a connection's password, API key or client secret was changed at its system, it
  leaked, or a person who knew it left.
- **What you see**, when a secret is wrong or old: tasks fail with "sign-in failed" or a refused
  API key, and a connection test fails
  ([A connection test fails](#a-connection-test-fails)).
- **What to do:**
  1. Get the new value from the other system. When it allows two at once, make the new one
     first, so nothing fails between the steps.
  2. Set it: on the connection's page (Connections, then the connection), press Replace beside the
     secret, type the new value and a reason, and Save. Or, in the server's container:
     `fcon connections set-secret <name> <secret> --reason "the old key leaked"`; it asks for the
     value on a terminal, or reads one line of standard input, and never shows it. The next task
     uses the new value.
  3. Test it: Test connection on the connection's page, or
     `fcon connections test <name> --package <folder>`.
  4. Remove the old value at the other system.
  5. Retry any task that failed meanwhile: `fcon retry <task id> --env <name>`, or Retry on its
     page.
- **Check it worked:** the test passes; `fcon connections show <name>` shows the secret set, by
  you, now; the audit log records the change with your reason, never the value.
- **The key the secrets are encrypted with** (`FCON_ENCRYPTION_KEY`): changing it, when it leaked
  or a person who knew it left, is its own procedure:
  [Changing the key secrets are encrypted with](#changing-the-key-secrets-are-encrypted-with).
  A secret that must be set again after its address changed:
  [A secret must be set again after an address changed](#a-secret-must-be-set-again-after-an-address-changed).

## Common situations

### The server is up but not ready

- **What it means:** `/readyz` answers `not ready`: the database can't be reached, or it waits
  for an upgrade.
- **First checks:** the server's log, which names the cause; `fcon db status`; the database's
  own health.
- **What to do:** start or reach the database; or run `fcon db upgrade`. The server becomes ready
  by itself once the database is.

### The record blocks are running out of days

- **What it means:** the server's log warns that the record blocks have partitions for fewer
  than 30 days after today. The stored data keeps each read's records in a table split by UTC
  day, and each upgrade makes the days from today through 90 ahead. When today's is missing,
  the server is not ready: no read can be stored.
- **First checks:** `fcon db status`; when the last upgrade ran.
- **What to do:** run `fcon db upgrade`, even with no upgrade waiting: it makes the missing
  days. The warning goes once the days are there.

### A person says they can't sign in

- **What it means:** usually a mistyped password, or repeated failures being slowed: after 3
  failures in 15 minutes for one name or from one address, each attempt waits, up to a minute.
  No account is ever locked.
- **First checks:** the audit records for that name (refused sign-ins, waits); whether the user is
  disabled (`fcon users list`).
- **What to do:** ask them to wait a minute and try once more. A lost password is reset by an
  administrator: "Reset the password" on the person's page under Administration, Users, or
  `fcon users reset-password <name>` on the server's machine. The new password works for one
  sign-in, then they choose their own; every session of theirs ends, and their API tokens keep
  working. The audit log records the reset, never the password.

### The first administrator's password was lost

- **What to do:** another administrator resets it on the Users page. With none, on the host,
  `fcon users reset-password <name>` gives it a password for one sign-in; the command asks for it.
  `fcon users add <name> --admin` makes another administrator instead.

### An operator's value is for a name the code no longer has

- **What it means:** a new package version no longer declares a flow, dataset or route that an
  operator had set a value for. The value is kept, never dropped, and does nothing until a later
  version declares that name again. Recording the version printed a warning, and the server's
  log has a `fcon.catalog` warning naming it.
- **First checks:** `fcon settings list` shows every operator value, flagged "no longer in the
  code"; ask the package's developer whether the name was renamed without `renamed_from`.
- **What to do:** if the name was renamed, set the value again on the new name; then, or if the
  name is gone for good, `fcon settings clear <name> <setting> --reason "..."`.

### A connection test fails

- **What it means:** `fcon connections test <name> --package <folder>` signed in with the
  connection's stored values, and the outside system refused, or gave no answer within 60 s.
  The reason is kept with the connection, secrets masked.
- **First checks:** `fcon connections show <name>`: each setting's value in force and where it
  comes from, and whether each secret is set, by whom and when.
- **What to do:** correct the setting with `fcon connections set`, or replace the secret with
  `fcon connections set-secret <name> <secret> --reason "..."` (the value is read from the
  terminal or standard input), then test again.

### A connection's page says "Testing…" and never ends

- **What it means:** Test connection on the page queued a request, and no worker has run it: a
  worker hosting the package version the request names claims it when it has room, and runs it
  within about a minute. A worker that died mid-test leaves it claimed until its lease of two
  minutes runs out; another worker then claims it again.
- **First checks:** `fcon workers`: is a live worker hosting that package version, and is it
  busy with `FCON_WORKER_TASKS` tasks at once? The request itself:
  `SELECT connection, package, version, state, lease_ends_at, created_by FROM
  fcon.connection_test_request WHERE state <> 'done';`
- **What to do:** start a worker with that package's folder, or give a busy one room; look at
  the worker's log for `fcon.worker` warnings ("a test's claim failed", "given up"). Each test
  run leaves one line under `fcon.connections` with its outcome.

### A task fails because a secret has no value

- **What it means:** the task's connector needs a secret its connection has no value for on
  the server, or the worker could not open it: the worker's log has a `fcon.worker` warning
  naming the connection and the secret ("no FCON_ENCRYPTION_KEY", or sealed under another key).
- **What to do:** set the secret with `fcon connections set-secret`; give the worker the same
  `FCON_ENCRYPTION_KEY` as the server; after the key was changed, give the old one as
  `FCON_ENCRYPTION_KEY_PREVIOUS` until `fcon secrets reseal` says it can be removed; after it was
  lost, set every secret again. Then retry the task.

### Changing the key secrets are encrypted with

- **When:** `FCON_ENCRYPTION_KEY` leaked, or a person who knew it left. Connection secrets, OAuth2
  tokens and package indexes' passwords are encrypted with it. When the key leaked together with
  a copy of the database, the secrets themselves are known: change each at its own system too.
- **What to do**, on one machine with `deploy/compose.yaml`; elsewhere the same, on every server
  and worker:
  1. Make a new key: `python -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"`.
     Keep a copy where the old one is kept, apart from the database's backups.
  2. In `deploy/.env`, set `FCON_ENCRYPTION_KEY_PREVIOUS` to the old key and `FCON_ENCRYPTION_KEY`
     to the new one.
  3. Restart the server and every worker: `docker compose -f deploy/compose.yaml up -d`. Everything
     keeps working: both keys open. One left on the old key alone can't open what is encrypted
     under the new one.
  4. Encrypt the stored secrets again, in the server's container so it has the server's keys, giving
     your own user name, an administrator's, and why:
     `docker compose -f deploy/compose.yaml exec server fcon secrets reseal --by <you> --reason "..."`.
     It is safe while everything runs, and to stop and run again.
  5. Check: run it once more. It must say "no secret was left to seal again" and that
     `FCON_ENCRYPTION_KEY_PREVIOUS` can be removed.
  6. Remove `FCON_ENCRYPTION_KEY_PREVIOUS` from `deploy/.env` and restart as in step 3. Keep the old
     key as long as a backup made before step 4 may be restored: that backup's secrets need it.
- **"Keep FCON_ENCRYPTION_KEY_PREVIOUS":** something was encrypted under another key while it ran,
  so a server or worker still runs with the old one. Restart it with the new settings; run it again.
- **"not sealed again: ...":** neither key opens that secret; the line says what to do. It was
  unreadable before too, so it does not keep the previous key needed.
- **Afterwards:** the audit log has one record of each run, by the person named, with its counts. No secret shows as
  changed: who set it, and when, stay as they were.

### A task fails with "read not configured" or "write not configured"

- **What it means:** the task's connector is a connector package's stream (it reads) or
  operation (it writes), and the side of its connection it uses has no value: no setting by an
  operator, the project or the environment, and no secret. The call stopped before it reached
  the other system, so nothing was read or written. A connector package's connection has a read
  side and a write side, set apart (ADR 0041); a read is never given the write side's values, so
  setting only one side is not enough for a flow that both reads and writes.
- **First checks:** the task's failure names the connection and the side, and says how to set
  it. `fcon connections show <name>` lists each side's settings and secrets as
  `read.<name>` and `write.<name>`, with their sources.
- **What to do:** set the side the failure names: `fcon connections set <name> <side>.<setting>
  <value> --reason "..."`, or `fcon connections set-secret <name> <side>.<secret> --reason "..."`
  (the value is read from the terminal or standard input), or on the connection's page. Test it
  with `fcon connectors check <name> --package <folder>`, then retry the task.

### A connection's self-check warns that writes are not separated from reads

- **What it means:** testing a connector package's connection (`fcon connections test`, `fcon
  connectors check`, or Test connection on its page) found every secret of the read side equal
  to the write side's, or, where an operator chose how each side signs in, one API key or one user
  on both: "warning: writes are not separated from reads: both sides use the same
  credentials"; for sides that sign in with OAuth2, one client id on both: "both sides sign in
  with the same client id". The test still passes. It is a choice the operator may make when the
  other system offers only one key, but then a read could change data with the credentials it
  holds. A package whose write side signs in with the read side's client by default (SAP S4 CPI,
  where CPI's roles and each entry point's allow-list keep the sides apart) is not warned about
  one client id: its write side's Sign-in line says "same client as the read side" instead.
- **First checks:** `fcon connections show <name>`, or the connection's page, shows the last
  test's lines; ask who looks after the other system whether it can give a user that can only
  read.
- **What to do:** where it can, give the read side a key of its own with display-only rights
  (`fcon connections set-secret <name> read.<secret> --reason "..."`) and test again. Where it
  cannot, leave it, and say so in the reason of the change.

### A task fails with "sign-in failed"

- **What it means:** the task's connection signs in with OAuth2 (its package declares
  `sign_in=`), and the side it uses couldn't get an access token. The reason follows the words
  "sign-in failed:". "the system refused the sign-in", "the client is not accepted" and the other
  OAuth2 reasons come from the system's token address; "the client secret and refresh token aren't
  set" and "the sign-in's secrets were not saved for its token and base addresses" mean the
  secrets are missing or were set for an address the side no longer uses; "the token address
  must use https" means the address is plain http on a server not set up for development. On a
  write side that uses the read side's client (SAP S4 CPI, its own client id and secret left
  empty), "the client secret isn't set" can mean the write side's token or base address differs
  from the read side's: the read side's secret goes only to the addresses it was entered for, and
  the page shows the write side's client secret as "Not set", "the read side's is for other
  addresses". Make the addresses the read side's, or set the write side's own secret. Every
  task of that side fails the same way, without calling the system, and the worker asks the
  token address again at most every 5 minutes (ADR 0044).
- **First checks:** the connection's page, or `fcon connections show <name>`, gives a Sign-in
  line per side: "sign-in failed at <time>: <reason>". The audit log has the failure, naming the
  connection and side. The worker's log has one line on `fcon.connections` per token call, with
  its outcome and OAuth2 code, never a token.
- **What to do:** fix what the reason names, on the side it names: set the client secret or the
  refresh token again (`fcon connections set-secret <name> <side>.<secret> --reason "..."`), or
  correct the token address or the client id. Any change to a side's sign-in clears its failure,
  so the next task signs in at once. Then retry the failed deliveries: a failed sign-in fails
  them for good, as any lasting error.

### A task fails with "the system refused the sign-in: check the connection's client details"

- **What it means:** the system turned down the access token a task sent, the worker got a new
  one and ran the task once more, and the system turned that one down too. The side is paused
  for 5 minutes ("paused until" on its Sign-in line): its tasks fail without calling the system.
  The usual causes are a client whose rights were taken away on the system, or a token issued for
  another organization or scope.
- **First checks:** the Sign-in line and the audit log, as above. Ask who looks after the other
  system whether the client still has its rights and scopes.
- **What to do:** fix the client on the system, or change the side's client id, scope or secret
  (which ends the pause at once). Then retry the failed tasks.

### A task fails because the API key, or the user and password, was refused

- **What it means:** "<connection>'s system refused the API key of the <side> side: check the
  connection's sign-in" (or "the user and password"): the other system answered a call with 401.
  The read's run, or the delivery, fails for good, not record by record: every call would be
  refused. "Holds a character no header can carry" means the key was saved with a space or a line
  break at an end, or a letter outside plain ASCII; it was never sent.
- **First checks:** `fcon connections show <name>`, or the side's card on the connection's page,
  shows the kind, the address, the header or user, and who set the secret and when. The card still
  says Ready: that means nothing is missing, not that the key was accepted. Ask who looks after the
  other system whether the key still works, which header it is sent in, and whether a word such as
  "Bearer" goes before it: a key is sent exactly as it was typed.
- **What to do:** on the page, press Change on the side's card and give the right values; or set
  one with `fcon connections set-secret <name> <side>.api-key --reason "..."` (`<side>.password`,
  or `fcon connections set <name> <side>.header <header> --reason "..."`). Test the connection: it
  asks the address itself, so a system that checks the key only on its other paths still passes.
  Then start the flow again, or retry the failed deliveries.

### A side is not ready to sign in

- **What it means:** the side's card says "Not chosen yet" or "Not ready", and its work fails before
  any call to the other system: "how the <side> side of <connection> signs in isn't chosen", or
  "the API key of the <side> side of <connection> isn't set", naming what is missing. A kind the
  package's version no longer offers counts as not chosen. With no value
  at all the side is "not configured" (above). The command line sets one value at a time, so a side
  set half way is in this state; the page saves a side whole or not at all.
- **First checks:** `fcon connections show <name>` gives a line for each side: "ready", what isn't
  set, or "not chosen yet". A secret that shows as set but fails as not set can't be opened by the
  worker: see "A task fails because a secret has no value".
- **What to do:** choose the kind and give its values on the page, or set what is missing: the kind
  is `fcon connections set <name> <side>.sign_in <kind> --reason "..."`, with `none`, `api_key`,
  `password`, `client_details` or `refresh_token` for the HTTP connector. Then start the flow
  again, or retry the failed deliveries.

### A secret must be set again after an address changed

- **What it means:** no secret goes to an address it wasn't typed for. When a side's address, or
  the token address of its OAuth2 sign-in, changes, the page refuses to save without the secret:
  "A new address needs the API key again. Nothing was saved." The command line makes the change and
  removes the secret, so the side's next task fails with "isn't set". Choosing another kind of
  sign-in removes the old kind's secrets too. "Must be set again: its address changed" means the
  secret is still kept, for an address the side no longer uses, such as when a new version gives the
  side another address: its card then says "Set for another address", and a version that needs it
  can't be switched on until it is set again.
- **First checks:** the audit log has the secret's removal, with the reason "the address changed" or
  "another kind of sign-in was chosen", beside the change that caused it. No value is in it.
- **What to do:** make sure the new address is the right one, then set the secret again, on the
  page or with `fcon connections set-secret <name> <side>.<secret> --reason "..."`. When the
  address was changed by mistake, put it back; the secret must be typed again all the same.

### A refresh token is refused when it is saved

- **What it means:** "already used by the <side> side of <connection>": one refresh token signs
  in one side only, because the system replaces it with each new token, and two sides holding one
  would undo each other (R13.20's note).
- **What to do:** get a refresh token of its own for this side from the system (below), and save
  that.

### Getting a Zakya refresh token

Zakya (Zoho's POS) signs in by refresh token, which the operator gets once (A15):

1. In Zoho's API console for the account's region (accounts.zoho.com, .in, .eu and so on: the
   region of the Zakya organization), add a **Self Client**. Note its client id and client secret.
2. Generate a code for the scopes the flows need (Zakya's read scopes for the read side, its
   write scopes for the write side), with a short lifetime. This code is **not** a refresh token:
   it lasts minutes and works once.
3. Trade the code for a refresh token at the same region's accounts address:
   `POST https://accounts.zoho.<region>/oauth/v2/token` with `grant_type=authorization_code`,
   `client_id`, `client_secret` and `code`. The answer's `refresh_token` is the value to save.
4. Save the client id as a setting and the client secret and refresh token as secrets of the side
   (`fcon connections set-secret <name> read.refresh-token --reason "..."`), and set the token
   address to that region's `https://accounts.zoho.<region>/oauth/v2/token`. Do the same, with
   its own code and refresh token, for the write side.

Pasting the code instead of the refresh token fails the first sign-in with "the system refused
the sign-in".

### A Postgres delivery fails because the record of changes is missing

- **What it means:** a route writing through the Postgres connector failed its block, or the
  connection's test failed its operations, with "the record of changes <table> is missing". Every
  Postgres write keeps a record of what it changed, in a table of the operator's database
  (`public.fcon_change` unless the connection's `change_table` names another), written with the
  rows; nothing is written without it (ADR 0042).
- **First checks:** `fcon connections show <name>` gives the connection's `change_table`; the
  last test's lines say which operations failed.
- **What to do:** create the table with the SQL in the package's README
  (`fcon_connector_postgres/change_table.sql`), as a user that may create tables, and give the
  write side's user `SELECT`, `INSERT`, `UPDATE` and `DELETE` on it. Test the connection again,
  then retry the delivery.

### A Postgres read or delivery fails because a side may not use a table

- **What it means:** "the read side may not read the table <table>" or "the write side may not
  write the table <table>": the database user of that side lacks the right. The read side needs
  only `SELECT` on what flows read; the write side needs `SELECT`, `INSERT`, `UPDATE` and
  `DELETE` on the tables its routes write, and on the record of changes.
- **First checks:** the task's log line names the connection's host and database, the table and
  what Postgres said (never a row's value or a password).
- **What to do:** grant the right to that side's user in the operator's database (never give the
  read side's user a right to change data, R13.20), then retry.

### A Postgres connection fails because of TLS

- **What it means:** the connection's test or a task says the database offers no TLS, or that
  the certificate could not be checked. The connection's `tls_mode` is `verify-full` unless set:
  TLS, with the database's certificate checked against the machine's trusted authorities and
  the host's name.
- **First checks:** whether the database offers TLS, and whose authority signed its certificate.
- **What to do:** turn TLS on at the database; for a certificate from a private authority, set
  `tls_mode` to `require` on both sides until the connector takes that authority's certificate;
  only for a database on the same private network, and with a reason, set `disable`.

### A DuckDB read or delivery waits because the file is busy

- **What it means:** "the file <path> is busy: <program> (process <number>) has it open". One program
  at a time may write a DuckDB file, and none may write while another reads it. The connector waits
  10 seconds for the file, then the task is tried again, 6 times over about half an hour.
- **First checks:** a program inside the worker's container is named with its process number there:
  `docker compose -f deploy/compose.yaml exec worker cat /proc/<number>/cmdline` shows it. "Another
  program" is one outside it, on the machine itself or in another container: on the machine,
  `sudo fuser -v <the file's path there>` lists who has the file open.
- **What to do:** close it there: often a DuckDB command line or a report tool left open. The next
  try writes the block. When the tries ran out, retry the delivery. For a report tool that must stay
  open, have it open the file for each query, or give it a copy.

### A DuckDB read or delivery fails because of its file

- **What it means:** "there is no file <path> on the machine <machine>": the path is wrong, the
  folder is not mounted in the worker's container, or another worker ran the task. "The worker's user
  may not open <path>": the package hosts' users have no right to the file or its folder. The
  connector never makes a file.
- **First checks:** `fcon connections show <name>` gives the path; look for it on the machine named
  (under Docker Compose that name is the worker's container id), inside the worker's container (`docker compose -f deploy/compose.yaml exec worker ls -l <path>`).
- **What to do:** correct the path, the volume or the rights as `docs/deploy.md`, "A DuckDB file",
  says; test the connection, then retry.

### A DuckDB or MotherDuck delivery fails because the record of changes is missing

- **What it means:** as for Postgres above: "the record of changes <table> is missing"
  (`main.fcon_change` unless the connection's `change_table` names another), and nothing was written.
- **What to do:** create it with the SQL in the package's README
  (`fcon_connector_duckdb/change_table.sql`), in the same file or MotherDuck database, test the
  connection again, then retry the delivery.

### An SAP read fails because SAP Integration Suite refused it

- **What it means:** "SAP Integration Suite refused reading the products (or prices), because its
  allow-list does not let the call through": the customer's iFlow lacks a call this package
  version makes. "the client may not call the iFlow's read entry point": CPI's role check refused
  it. "it answered <status>" is another failure of CPI's own (its route to SAP, Cloud Connector).
- **First checks:** the task's log line gives the read's correlation id; find the message with
  that application id in CPI's message monitor. Test the connection: its read side's line names
  the calls the iFlow's allow-list lacks.
- **What to do:** import the iFlow archive this package version builds
  (`python -m fcon_connector_sap_s4_cpi.iflow fcon-iflow.zip`) and deploy it; check the technical
  user has the role `fcon.read`. Never widen the read allow-list by hand. A posting that fails the
  same way ("refused posting the sales orders") is the write entry point's: its role is
  `fcon.write`, and its allow-list is never widened by hand either.

### An SAP read fails because SAP refused it

- **What it means:** "SAP refused reading the products: <SAP's message>": the iFlow passed the call
  and SAP answered with an error, such as a missing authorization of the SAP user behind the iFlow.
- **First checks:** SAP's message in the task's failure; the message in CPI's monitor by the
  read's correlation id.
- **What to do:** ask the SAP basis team to give the iFlow's SAP user the display rights the
  message names (display only, R13.20), then retry.

### An SAP connection test says the iFlow is older than the package needs

- **What it means:** "the iFlow is version <v> and the package needs <need>": the archive deployed
  in CPI was built by another package version.
- **What to do:** build the archive with the installed package version and import it into CPI,
  then test again.

### A web API read stops for a page, a cursor or a link seen before

- **What it means:** "the cursor came back a second time, reading <path>", "the link came back a
  second time" or "page <n> of <path> gave the same records as an earlier one", or "20 pages of <path> in a row brought
  no record": the API sent the
  HTTP connector's read back to where it had been, so it would never have ended. It stopped, and
  the dataset is as it was before the read.
- **First checks:** the message names the path as the flow wrote it. Ask the API for two pages in a
  row by hand: does the second hold other records, and another cursor or link? An API that ignores
  the page parameter gives its first page every time.
- **What to do:** when the flow names the wrong parameter or the wrong way pages follow, its
  developer corrects `pages=`. When the API itself repeats a page, tell who looks after it. Then
  start the flow again.

### The path for one record of a web API finds none

- **What it means:** "the path for one record, <path>, finds none": an event named a record, the API
  answered "not found", and it said the same of a record its own list gives. So the path is most
  likely wrong, and nothing was deleted. "Answered 404 with something other than JSON" means the
  same: a proxy's page, not the API's answer.
- **First checks:** ask the API by hand for a record its list gives, at the side's address and the
  flow's `one=`.
- **What to do:** correct the address, or have the flow's developer correct `one=`. The event is tried
  again; one set aside meanwhile is retried by hand.

### A web API has a record already, and it is set aside

- **What it means:** "the API has it already, perhaps an older version, and the flow gives no call to
  update it", or "the hub doesn't know the API's id for it": an earlier try reached the API and its
  answer was lost, so the hub can't tell which version is there. It never takes that for written.
- **First checks:** compare the record in the API with the one set aside.
- **What to do:** have the flow's developer give `update=` (by `{key}`, or with the right
  `created_id=`), then retry the record. If the API's record is right already, dismiss it.

### A web API read finds no records where the flow says, or more pages than it names

- **What it means:** "the answer of <path> has no list at "<place>"", or "is not a list": the
  records are not where the flow's `records=` says, often because the API changed its answer or the
  address is another version of it. "The answer of <path> has more pages, and the flow names no way
  they follow", or "the way the flow names did not find the next": the answer itself says there is
  more than the flow would read. "No record on page <n> of <path> has the field "<key>"": `key=` names
  a field the records don't have. The read fails and keeps none of its pages, so part of a list is
  never taken for the whole.
- **First checks:** the side's address on the connection's page, its version part above all. Ask
  the API for that path by hand and look where the list is, and for a next link in its `Link` header
  or a field such as `next`, `next_cursor` or `has_more`.
- **What to do:** correct the address if it is the wrong one (its secret must then be typed again).
  Else the flow's developer corrects `records=` or gives `pages=`, and publishes a new version. Then
  start the flow again.

### A record gone from a web API's list is still in the dataset

- **What it means:** nothing is wrong. The HTTP connector never deletes a record because a list no
  longer gives it: a filter, a page that moved or a fault of the API looks the same as a delete. The
  hub will ask the API for the record by its id and delete one it says is not there; that is not
  built yet (#206). Until then it deletes a record when the API gives it with the mark the flow
  names (`deleted=`), or when an event names it and the API answers its own path (`one=`) with "not
  found" (404 or 410), while that path finds another record.
- **First checks:** `fcon check` in the flow's project warns `missing-records-kept` for the dataset,
  and says what its flow can give. Ask the API for the record by its id: is it really gone, or only
  left out of the list?
- **What to do:** where the API marks deleted records, or can send an event for one, the flow's
  developer adds it. Else remove the record at the destinations by hand if it does harm there. Never
  read the dataset with `change=fc.Full()` instead: that deletes whatever a list leaves out.

### An SAP posting fails because SAP refused the security token

- **What it means:** "SAP refused the security token for posting the sales orders (or the goods
  movements), after fetching it again": SAP turned down the token the connector fetched for the
  block, and the one it fetched again for the same document. The connector never fetches a third
  time, so nothing loops. A session SAP drops at once (a load balancer without sticky sessions in
  front of SAP, a session timeout set very short) causes it.
- **First checks:** the task's log line gives the block's correlation id; find the message with
  that application id in CPI's message monitor and see SAP's answer to the post. Test the
  connection: its write side fetches a token on each operation's documents.
- **What to do:** have the SAP basis team check that SAP keeps the session the token was fetched in
  (sticky sessions to one application server, the session timeout); then retry the delivery. The
  sales already posted are found by their reference and not posted again.

### A sale is refused by SAP

- **What it means:** the delivery's outcome for that sale is refused with SAP's own message, such as
  "The material FG-9999 does not exist or is not activated.": SAP turned down that document (400,
  404, 409 or 422). The other sales of the block were posted.
- **First checks:** the delivery's outcomes (`fcon deliveries`), the message for the sale.
- **What to do:** correct what SAP names, in SAP (the product, the customer) or in the flow's route
  transform (the order type, the plant, the movement type); the sale is sent again with its next
  change, or by replaying the delivery.

### A posted sale changed, and its change was refused

- **What it means:** "posted as sales order 1000000001 (or material document 2026/4900000001):
  change or cancel it in SAP": the sale had been posted, and a later version of it, or its delete,
  reached the operation. The hub never changes or deletes a posted document.
- **What to do:** make the correction in SAP: change or cancel the sales order, or reverse the
  material document there. The refusal stays as the delivery's outcome; nothing else to do in the
  hub.

### A posting fails because SAP holds two documents for one sale

- **What it means:** "SAP holds two sales orders (or material documents) for INV-000001,
  1000000001 and 1000000002: remove the one posted twice in SAP, or change its customer reference so it
  no longer names the sale, then retry": a block that may have
  reached SAP was looked up before it was sent again, and SAP held two documents with that sale's
  reference. Someone posted the sale by hand, or another system used the same reference.
- **First checks:** both documents in SAP; which one is this hub's (its creation time, the CPI
  message by the block's correlation id).
- **What to do:** delete the extra sales order in SAP, or change its customer reference; for a
  material document, reverse the extra one and change its reference document, since a reversal
  keeps the original with its reference. When one document names the sale, retry the delivery: it
  finds that one and keeps its number.

### The dashboard says other files are being uploaded

- **What it means:** the server is receiving two package files on the Packages page already, the
  most it takes at a time, and refused a third before reading it; or a publish waited 15 minutes
  for the one before it. Nothing was kept.
- **First checks:** the `fcon.registry` log lines name each publish that ends, and each upload that
  was cut off or stopped arriving. An upload that sends nothing for a minute, or
  takes over an hour, is ended.
- **What to do:** press Publish again in a few minutes, or use `fcon publish`, which has no such
  limit. If a file often stops arriving, check the network and any proxy's limit on a request's size
  or time in front of the server.

### The dashboard says the server has no room to receive a file

- **What it means:** the disk where a package file waits while it arrives is full, or can't be
  written. Nothing was kept. The `fcon.registry` log line has the system's error.
- **First checks:** the free space of the folder `TMPDIR` names (the volume `server_uploads` in the
  standard setup): it needs twice the largest file (`docs/deploy.md`).
- **What to do:** free space there, then publish again; `fcon publish` needs no such space.

### A publish fails because a package index can't be reached

- **What it means:** `fcon publish` was refused with `publish-index`, or the Packages page with the
  same words: the server could not reach
  one of the environment's package indexes to fetch a library the package's lock pins. Nothing
  of the version was kept; the same command can be run again.
- **First checks:** `fcon registry indexes list` on the server's machine shows the indexes, in
  the order they are asked (PyPI's when none is listed). The `fcon.registry` log line of the
  refusal names the index's address, never its password. Check the server's network route to it,
  and its proxy settings.
- **What to do:** fix the route, or the index's address or password (`fcon registry indexes
  remove`, then `add`), and publish again; or build the file with its libraries (`fcon build
  --bundle`), which needs no index.

### A publish fails because the registry's quota is used up or the publish rate is reached

- **What it means:** `publish-quota`: the tenant's registry holds as much as its quota allows
  (10 GB unless set), counting uploads that haven't finished. `publish-rate`: the token or user
  has tried as many publishes in the last hour as it may (20 unless set), refused and broken-off
  ones included. A rate reached by a CI token no one expected to publish that often may mean the
  token leaked.
- **First checks:** `fcon registry limits` on the server's machine shows the limits. For the
  rate, the audit log shows who published and when. An administrator sees both on the dashboard,
  under Administration.
- **What to do:** for the quota, an administrator raises it (the Registry page, or `fcon registry
  limits --quota-gb <n>`); a withdrawn version that is not installed gives back its file's space
  (`fcon withdraw`). For the rate, wait for the hour to pass or raise it (`--publishes-per-hour
  <n>`); if the token may have leaked, revoke it (`fcon tokens revoke`) and make a new one.

### An install waits for a worker

- **What it means:** `fcon install` says `waiting for a worker`: no worker of the environment has
  been heard from in the last 30 seconds, so no one has taken the install. It stays queued and
  starts as soon as a worker runs; nothing is lost.
- **First checks:** `fcon workers` (or `fcon status --env <name>`'s live workers). The worker's
  log names each install it takes (`install request …, try N: …`) under `fcon.worker`.
- **What to do:** start a worker (any worker installs, whatever it hosts), then run the same
  `fcon install` again to see the outcome. An install still `installing` after its worker ran it
  is finished by the scheduler within 30 seconds.

### An install is refused by its load check

- **What it means:** `install-load`: the version's code failed when the worker imported it (the
  answer gives its last error line), its process crashed three times (killed, out of memory, or
  past 60 seconds), or what it declares is wrong. `install-environment`: a file or library wheel
  is missing from the registry or doesn't match its hash, or a library has no wheel for the
  worker's machine. The version can't be used; the version before it is not touched.
- **First checks:** the `fcon.registry` log line of the refusal, and the worker's `fcon.worker`
  lines for the request (each try and its time). Run `fcon test` and `fcon build` on the
  project at that version: the load check imports the code as they do, without the server's
  settings.
- **What to do:** fix the code or the lock, publish a new version, and install that. A refusal
  caused by the worker's machine (memory, a missing wheel for its processor) is fixed there, and
  the same version installed again.

### A switch waits, or keeps failing

- **What it means:** `fcon packages --env <name>`, or the dashboard's Packages page, shows
  `switching to <version>`: the version
  switched on still serves, and no worker has started the target yet (`fcon switch` said
  `waiting for a worker` when none was heard from). `failed to switch to <version>: <error>`:
  ten starts failed in total, across workers, and the version before it stays on. Each start
  is counted with its error; each worker waits 1, 2, 4, 8, then 10 minutes before its next try.
- **First checks:** the error on `fcon packages`, and the worker's `fcon.worker` lines: "a start
  of <package> <version> failed (N of the switch's, so far): <error>" or "started <package>
  <version>: switched on". "its code crashed when it was imported" is the load check's error,
  as at install.
- **What to do:** fix the cause (the code, the worker's machine, its free host slots), then
  `fcon switch <package> --restart --env <name>` to try again from no failed starts, or
  `fcon switch <package> --cancel --env <name>` to give up, or press Try again or Cancel the
  switch on the package's page; a person's own switch to another
  version replaces it. A cancel needs `--reason` in production, as a switch does.

### A switch fails with "no free host slot"

- **What it means:** the worker had every host slot (`FCON_WORKER_TASKS`) busy with a task when
  it tried to start the target. Only a free slot, or one whose idle host it can close, takes a
  new version; a running task is never stopped for a switch.
- **First checks:** `fcon workers`: how busy each worker is, and how much work waits. Long reads
  or deliveries keep slots busy.
- **What to do:** usually nothing: the next try, after its wait, finds a slot when a task ends.
  If it keeps failing, start another worker, or raise `FCON_WORKER_TASKS` on one, then
  `fcon switch <package> --restart`.

### A package runs a withdrawn version

- **What it means:** `fcon packages` flags `running a withdrawn version`: the version switched on
  was withdrawn (`fcon withdraw` warned so). It keeps serving; no install chooses it again, and
  no switch goes back to it.
- **First checks:** why it was withdrawn (the audit record of the withdraw, and its reason).
- **What to do:** switch to another installed version, or install a fixed one and switch to it:
  `fcon switch <package> <version> --env <name> --reason "<why>"`. Uninstalling it is refused
  while it is switched on.

### Reading the connector packages' log lines

- **Where:** every line about connector packages is on the logger `fcon.connectors`, one JSON
  object per line with the `tenant`; none holds a setting's or a secret's value.
- **A self-check:** one line per test of a connector package's connection, from the command
  line or a worker: "tenant <tenant>: <who> self-checked <connection> with <package>:
  <outcome>: <lines>", the lines as each part and its outcome ("read side ok, stream invoices
  ok, operation stock not_tried"). The reasons are with the test: `fcon connections show <name>`.
- **A refused binding:** a warning when loading a flow package's code refuses how it uses a
  package, before anything runs: "refused binding the <stream|operation> <name> of <package>:
  <code>: <message>", such as `option-not-overridable` for an option the package does not let a
  flow set. It is the developer's to fix in the flow's code; `fcon check` shows the same.
- **What uses which package:** `fcon connectors list`, or the Connectors page, lists the
  connector packages the recorded code uses, with their versions and the flows that use them.

### Work waits, and no worker runs it

Open the dashboard's Workers page, or run `fcon workers` (with `docker compose -f deploy/compose.yaml exec worker` before it on one
machine). A worker shown as gone has been silent for 30 s: look at its logs, and restart it. A
version listed as one no worker hosts needs a worker started with that package's folder; until
installed versions are hosted (#68), the setup's worker hosts none, though it installs them. A read that ends with "its
package crashed" counts against its task; at the third it fails: read the worker's log lines
naming the task (`package host … said:`) for the package's own output.

`fcon workers` also counts the work waiting by kind (`waiting: 1 plan, 0 read, 0 seal, 0
deliver`; `--json` gives it under `"waiting"`). What piles up says where to look:

- **plan or seal:** any worker runs them, whatever it hosts, so none is running or all are busy:
  start one, or raise `FCON_WORKER_TASKS`.
- **read or deliver:** only a worker hosting the version runs them; the versions no live worker
  hosts are listed below the count. Deliver tasks also wait, on purpose, behind an earlier
  delivery of their route and slice, while a route is paused, or while another sender holds the
  delivery (a minute, the pause, a lease): `fcon data deliveries <route>` says which.

### Work waits for a budget

A read, a delivery or a pushed dataset's fetch whose dataset or route names a budget stops when a
window of the budget's limits is full, and waits until it frees, spending none of its tries. It
is shown, not failed: the run's page and `fcon runs` say "waiting for budget shop-api until
2026-12-22 00:00:00 UTC" (the end of the window that was full, in UTC); the worker logs a
`fcon.budgets` line naming the task, the budget, the full window and its end.

- **First checks:** `fcon budgets` lists each budget the code names or an operator set, its limits,
  its reserved share and the calls used in each window now (`--json` gives each window under
  `"windows"`), and so does the dashboard's Budgets page. A day's limit used up waits until 00:00
  UTC; a second's or a minute's frees within seconds.
- **It carries on by itself:** the server's scheduler leader wakes every task whose window has
  ended (every 5 s, so a per-second wait can last a few seconds longer), and calls given back by
  other work wake waiters sooner. With no `fcon server` running, nothing wakes them (see "A flow
  doesn't run on its schedule"). A read carries on from the last block it wrote; a delivery is
  back to waiting with the tries it had left, none spent on the wait, and sends its unfinished
  block again, which its idempotency
  keys make harmless; a fetch's events wait untried.
- **A big delivery or fetch:** a batch needing more calls than the budget's smallest window allows
  is cut to fit when it starts, so it finishes window by window: the task's log says "split to fit
  budget shop-api: 1,000 calls per hour; 5 blocks", then "block 2 of 5 sent" as it goes (5,000
  changes at 1,000 an hour take about 5 hours). A delivery started before its limit was set or
  lowered keeps its blocks: if one of them needs more calls than a window allows, raise the limit.
- **To release it now:** raise or clear the limit, `fcon budgets set shop-api --per-day 200
  --reason "the shop raised our plan" --env <name>` (or `fcon budgets clear shop-api`), at the
  operator role; a protected environment needs the reason. The budget's waiting work is queued at
  once. Raise a limit only to what the other system allows: the budget is there so its 429s and
  blocks never happen.
- **Urgent work starved by other work:** give the budget a reserved share (`--reserved 30`) and
  make the urgent flow or route high priority (`fcon settings set <flow or route> call-priority high`);
  normal work then stops short of the reserved share.
- **It waits though calls are left:** when the budget's source can fetch a record by its key, scheduled
  work (polls, comparisons) stops at nine tenths of each limit, and so does urgent work (events, syncs by
  hand); the last tenth is kept for the other (ADR 0056). Limits under 10 keep none.

### Work fails as never fitting its budget

Work never waits for a budget for ever (convention 19). It fails, lasting, saying so:

- "one call counts as 20 and shop-api allows 10 a second" ("at normal priority" when the reserved
  share is what leaves too little; "the rest kept so urgent and scheduled work can't stop each other"
  when the kept tenth is): one call costs more than the budget's shortest window could
  ever allow. It fails at its first try and made no call.
- "never fits budget shop-api (1,000 calls per hour): raise the limit or retry": since its last
  step a wait keeps (a read's block moving its cursor on, a delivery's block done), the work has
  spent all the budget's longest limited window allows, within one such window, so after a wait it
  would replay the same calls and stop at the same point, every window. Typical causes: a limit
  lowered after a delivery cut its blocks, a source that makes more calls per block than a day
  allows, a reverse or a pushed dataset's comparison (which start over after a wait) bigger than a
  window. Work
  that replays within a shorter window (a minute's, say) is stopped by the next entry instead.
- "made no progress through budget shop-api in 3 waits: other work takes its calls, or each try
  replays the same calls; raise the limit, give this work a reserved share, or retry": the work
  waited three times in a row without a step a wait keeps in between. Other work at the same or
  higher priority keeps taking the window first, or the work's first step needs more of the
  window than is left each time. Raise the limit, or give this work a reserved share and make it
  high priority (above), then retry it.
- "grants of calls in a row ended before a call could use them": the worker reaches its
  supervisor too slowly for a per-second budget; check the worker's machine and network.

Work that only needs more calls than a window allows, across several blocks, is never failed:
it waits for the next window and carries on.

- **What to do:** raise the limit it names, if the other system allows it, or make the flow or
  route high priority (`call-priority`) when the budget keeps a reserved share; or have the
  connector count the call as less, if it truly costs less. Then `fcon retry <task id>`.

### A webhook's change is late

A flow runs an event's work before its scheduled reads, and those before its full comparison (ADR
0056). When an event's change still comes late:

- **See what waits, by what started it.** `last_claimed_at` says when work of that sort last started:

  ```sql
  SELECT flow.name, task.trigger, task.kind, task.state, task.waiting_reason, count(*),
      min(task.created_at) AS oldest, max(task.last_claimed_at) AS last_claimed_at
  FROM fcon.task AS task
  JOIN fcon.catalog_entry AS flow ON flow.tenant_id = task.tenant_id AND flow.id = task.flow_id
  WHERE task.state IN ('queued', 'claimed', 'waiting')
  GROUP BY 1, 2, 3, 4, 5 ORDER BY 1, 2;
  ```

- **A comparison is sealing the same slice:** a comparison and an event's fetch read side by side, but
  the slice's events wait while the comparison seals, once per comparison: about 110 s per million
  unchanged records of a pushed dataset (about 11 s per 100,000), so a pause of that length during the
  nightly comparison is expected. They go on once its seal ends.
- **Every place of the workers is taken:** a worker keeps its last place for urgent work only when
  `FCON_WORKER_TASKS` is 2 or more. Raise it, or start another worker.
- **It waits for a budget:** see "Work waits for a budget".
- **An earlier delivery of the slice is failed or held:** see "A route is stuck behind a failed delivery".

### A worker refuses to start: "Package hosts can't run isolated on this machine"

- **What it means:** the worker has a pool of host users (`FCON_HOST_USERS`, set by the image),
  so it runs each package host as one of them, and a step it needs for that failed. It names the
  step, what it found and what to do. Nothing was written: it never reached the database.
- **First checks:** run the same steps by hand and read them, one per line, `ok` or `no`:
  `docker compose -f deploy/compose.yaml run --rm --no-deps worker worker --check-isolation`
  (docs/deploy.md, "Package hosts kept apart"). `root` or `rights`: the worker's container lost
  `user: "0:0"` or its `cap_add`. `tasks at once`: `FCON_WORKER_TASKS` is above the pool's size.
  `folders`: `/var/lib/fcon/hosts` is not root's, or others can write to it. `test host`: the
  machine or its runtime refuses user switching (a security module, a rootless runtime).
  `cache`: a pool user can't read `FCON_WORKER_CACHE` (set under root's home, or a folder above it
  not 0755); leave it unset for `/var/cache/fcon/environments`.
- **What to do:** fix the step the check names and start the worker again. If the machine can't
  allow it, decide whether to run hosts unisolated (below), or move the worker to one that can.

### A worker runs its package hosts unisolated

- **What it means:** `FCON_HOSTS_UNISOLATED=on`: hosts run as the worker's own user. Package code
  can read the worker's database password and other packages' processes and files. `fcon workers`
  shows the worker as `unisolated`, the audit log has its row's insert with the reason "package
  hosts run unisolated (FCON_HOSTS_UNISOLATED)", its log warns once at start, and every dashboard
  page tells an operator "Package code is not isolated: it can read the worker's database
  password." while it is live.
- **First checks:** was it on purpose? Run the isolation check above on that machine.
- **What to do:** when the check passes, remove `FCON_HOSTS_UNISOLATED` and restart the worker;
  the warning goes once no live worker runs unisolated (30 s after it was last heard from).

### A pool user is not given to another host

The worker's log (`fcon.hosting`) says "pool user fcon-host-<n> is not given to another host: it
could not be cleaned" and why. Before a pool user serves a new host, and once its host has ended,
a process run as that user kills every process left under it and empties its folder; one that
can't be cleaned is kept out until the worker restarts, and the worker has one host slot fewer.
Restart the worker; if it keeps happening, a package starts processes faster than they are
killed: find which from the worker's log lines naming the tasks before it.

### A task's log is missing lines on the dashboard

A task's page and its run's log show the lines its package logged, kept by the worker. A worker
that could not write them logs one `fcon.hosting` warning per task, "its log lines could not be
kept", and the task goes on: the lines are still in the worker's own log. Look at the database's
health (`fcon db status`). Past 10,000 lines a task's further lines are dropped, with one line
saying so.

### A flow doesn't run on its schedule

`fcon workers` names the server scheduling (`scheduling: <host>:<pid> since <time>`). "no
server schedules." means no `fcon server` holds the scheduler's lock: start one, or read the
servers' `fcon.scheduler` log lines (a term taken or lost, the database out of reach). Every
start is recorded: `fcon runs <flow>` shows a skipped run with its reason. "flow switched off"
and "paused": the flow's `on` and `paused-until` (`fcon settings`). "previous run still going":
the flow's `overlap` is `skip` and its last run hasn't ended. "caught up as one run" or "missed
while down": the servers were down, as `catch-up` says. A flow with no run at all and no
skipped one: look for "schedule cannot be read" in the leader's log (a time zone or schedule the
product doesn't know).

When the clocks go back, a local time that happens twice starts once, at its first occurrence
(#42): a schedule every minute or every hour has no starts during the repeated hour.

The scheduler's lock needs a session of its own: behind a connection pooler in transaction mode
several servers each think they hold it, and their ticks keep failing on a passed term ("term N
lost"). Point the servers at Postgres directly, or at a pooler in session mode.

### A read fails "over its time limit"

A read may run for an hour (`FCON_WORKER_READ_TIME_LIMIT`, in seconds, on the workers). Past it the
worker stops the read, throws away what it had read and tries again later, from where it started:
six tries in all, then the read and its run fail. The last attempt says "over its time limit, and
what it read is not kept, so each try starts over".

A read of changes that is only long doesn't fail this way: it stores what it has read every 200,000
changed records, so its next try starts further on and uses up no try.

- **First checks:** the run's page shows each attempt and the read's log. Several attempts that each
  ran the whole time limit, with records coming in, mean a slow or large read; a log that stops at
  the same place each time means a source, or its package, that hangs there.
- **What to do:** for a large read, raise `FCON_WORKER_READ_TIME_LIMIT` on every worker and restart
  them, or have the developer split the dataset into smaller slices. For one that hangs, fix the
  source or the package. Then start the flow again: a failed run is final, and the next run reads
  from where the last sealed one stopped.
- **When to escalate:** a read that hangs with a source that answers other clients goes to the
  package's developer, with the attempts' log.

### Deliveries were skipped: "its route is no longer in the code"

A new version of a package was switched on that no longer has the route, so nothing can send what
still waited for it. Each such delivery is skipped with that reason, instead of waiting for good;
an undo not finished is given up ("its undo did not finish"). Deliveries whose flow left but whose
route is still there need nothing: the new version sends them, in order.

- **First checks:** `fcon data deliveries <route>` lists them, by the route's old name. The worker
  that took the switch live logged how many went on and how many ended: "of the flows shop-flows 1.3
  no longer has, 2 deliveries go on with it, 1 ended with their route".
- **What to do:** nothing, if the route was dropped on purpose. If not, switch to a version that has
  the route (`fcon switch <package> <version>`): it starts from the dataset's current state, so every
  record is sent again. Records deleted at the source meanwhile are not in that state: remove them at
  the destination by hand. An undo given up is finished by hand at the destination.

### A deliver task failed

A deliver task fails with its delivery: a lasting error from the destination, the route's last
try, or a third crash of its package. The delivery's attempts say why.

- **First checks:** `fcon data deliveries <route>` shows the failed delivery and its attempts;
  `fcon runs` shows the run succeeded all the same (a delivery fails alone). On the dashboard, the
  route's page groups its failed deliveries by error, and a delivery's page shows its attempts.
- **What to do:** once the cause is fixed, press Retry on the delivery's page, or use either
  `fcon retry <task id>` (the worker's log line
  `deliver task <id> of delivery <id>, route <name>, failed` names the task; it is queued again,
  and its worker moves the delivery back to waiting with fresh tries) or `fcon data retry
  <delivery id>` (the delivery moves to waiting and gets a new deliver task). One of them is enough;
  the next section covers what stays stuck behind it meanwhile.

### A route is stuck behind a failed delivery

A route works each slice in order, so one failed delivery stops that slice on that route, and
only there (other routes and slices go on).

- **First checks:** `fcon data deliveries <route>` lists the slice's deliveries; the failed one
  shows its attempts, each with the error kind and message, and the ones behind it say which
  version they wait behind. `fcon data set-aside <route>` lists records refused one by one. On
  the dashboard the route's page groups its failed deliveries by error, a delivery's own page says
  which version it waits behind, and the Set aside tab sends a record again or dismisses it with a
  reason; one set aside as it was read has no route, so it can only be dismissed.
- **What to do:** if the cause is fixed (a password, a missing field at the destination),
  `fcon data retry <delivery id>`. If a newer version holds the slice's whole state, `fcon data
  supersede <delivery id> --by <newer id>` lets the newer one carry it. If the version should
  never go, `fcon data skip <delivery id> --reason "..."`; the skip is recorded with the reason.
  A delivery held for approval waits for an approver (the Holds page, or `fcon holds`).
- **To stop sending meanwhile:** pause the route on its page, for 1 hour to 7 days. The pause ends by
  itself, or with Resume; what was read meanwhile then goes.
- **When to escalate:** a delivery that fails again after a retry, with an error that names the
  product rather than the destination, goes to the developers with its attempts' output.

### A delivery waits behind another slice

On a route of a dataset split by a value, a day or a month, a record can move to another slice (its
order's day changed, say), so the route sends one slice at a time: a delivery waits while one of
another slice is being sent, and the next to go is the earliest waiting one that can. Otherwise an
older copy, still being sent from one slice, could land after the newer one from another and
overwrite it. A route of a dataset split by key hash, or not split, sends its slices side by side.

- **First checks:** on the dashboard, the waiting delivery's page shows "Waits behind" with the
  version and the slice, for example "version 1 in slice 18 Oct 2026", and links to that delivery.
  The deliver task's waiting reason, `waiting behind delivery <id>, <state>`, names it too. A wait
  behind a delivery that is being sent ends by itself when that one ends.
- **What to do:** usually nothing: the route works through its slices in order. A failed or held
  delivery stops its own slice only; settle it as the section above says. If a route waits long
  behind one delivery being sent, look at that delivery: a slow destination, or a budget it waits
  for. A failed delivery retried later never overwrites a newer copy sent meanwhile: the sender
  leaves out what the route holds newer. A delivery left "applying" whose deliver task failed (its
  workers stopped three times with no recorded end) holds up only its own slice: retry its task
  once the cause is found. While a newer delivery of the route failed, or waits again after a try,
  it may have written at the destination with nothing recorded, so a retry or replay of an older
  one is refused, naming it: retry that one first, or check the destination and skip it.

### Changes wait for approval

A route's approval gate holds unusual changes for a person and sends the rest (issue #171;
`docs/server-commands.md` § Holds). **A route with no approval setting holds a mass delete**: by
default 100 records or 10% of what the destination has, whichever is reached first, and never
fewer than 10.

- **First checks:** the Holds page, or `fcon holds --env <name>`, lists the holds; one past its
  route's `hold-alert-after` (a day by default) says "waiting too long". `fcon holds show <hold>`
  says what each change would do, what the destination has and why it waits. `fcon data deliveries
  <route>` shows a held delivery with its own reason. The worker's `fcon.approvals` log lines give
  counts and rules' names, never a key or a value.
- **What waits behind it:** later changes of a waiting record or group wait behind it, and a
  delivery waiting whole holds back the later ones of its slice; `show` counts them (`BEHIND`).
  Other records and slices go on. A child record waits as long as its parent waits for approval.
- **What to do:** decide it on its page, or with `fcon holds approve|reject <hold> --reason "..."`:
  whole, by reason, by group or by record, its deletes apart from its other changes. A change that
  waits again after an approval, "changed at the destination since it was approved", was changed
  there by someone else: look at the new value and decide again. One that waits again every time is
  a field the destination changes on its own (a timestamp, a counter): reject it and have the route
  stop sending that field, or drop the rule that compares it.
- **It waits whole, saying "how many records it would delete is not known":** a route that replaces
  slices compares a replacement with what its last one sent, and those answers have expired
  (`keep-answers`). Approve it after checking what the slice holds, or reject it.
- **Fails, lasting, "record(s) of the slice can't wait: it needs approval and holds a secret of the
  connection":** a slice's replacement
  needs approval but a record of it holds one of the connection's secrets, which is never stored.
  Fix the transform that puts the secret in the record, then `fcon data retry`. On a route that
  doesn't replace slices such a record is set aside instead, saying the same.
- **An approver sees keys and rules but no values:** they lack the personal-data right. An
  administrator gives it on the Users page, or with `fcon users set-grants <name> --personal-data
  yes`.
- **Too much waits, or too little:** the route's What waits tab says how many of the last 7 days'
  changes each rule or limit would have held, and tries a value before it is saved. It gives no number
  for a rule with a limit to someone without the personal-data right, where the dataset has personal
  fields. "No change read sends its field" means the rule's field is misspelled, or no longer sent.
- **A rule shows with symbols but was saved in words:** rules are written `price change > 30%`,
  `price < 1.00`, `price > 9999` (ADR 0059); one stored earlier as `price moves over 30%` still holds
  the same and is shown with symbols. A version from before that ADR refuses a rule saved with
  symbols: after going back to one, set the rule again in words.
- **To stop the gate at once:** `fcon settings set <route> approval never --reason "..."`, or the
  same mode on the What waits tab. A rule or limit the flow requires stays.
- **Going back to the version before the gate:** decide every waiting hold first. That version
  ignores the kept changes, so an undecided hold of records is never sent.
- **When to escalate:** a hold that shows no changes while it waits, or a delivery held with a
  reason that names no rule.

### A delivery fails because a looked-up state is gone

A route transform that looks up another dataset reads it as of the commit its delivery pinned
at its first lookup, so every retry sees the same state. A delivery keeps that state from
compaction until it ends; a replay copies the commit of the delivery it replays, whose state may
have been compacted away since. Its lookup then fails the delivery, never reading newer state.

- **First checks:** `fcon data deliveries <route>` shows the failed attempt, whose message says
  the base of the looked-up dataset as of a commit is expired and cannot be read as of the
  pinned commit.
- **What to do:** the state cannot come back, so retrying fails again. If a newer version of
  the slice carries what it should send, `fcon data supersede <delivery id> --by <newer id>`;
  otherwise `fcon data skip <delivery id> --reason "..."`.
- **When to escalate:** the same failure on a delivery that is not a replay: its pin should
  have kept the state, so it goes to the developers with the attempt's output.

### Events pile up in the inbox

Each pushed event is kept at once and sealed a few seconds later by its slice's seal task, on a
worker that hosts the package. Events that only name a record wait while their source can't be
fetched, and are tried again after 30 s, 2 min, 10 min, then every hour (or after the wait the
source asks for, when longer), for the dataset's `retry-for` (7 days by default, counted from
when the event was stored).

- **First checks:** the worker's log line for each seal names the slice, the events taken, the
  keys fetched, failed and set aside. `fcon workers` shows whether a worker hosts the package's
  version and how much work waits. Waiting events of a switched-off flow are expected: they wait
  until it is on again.
- **What to do:** start a worker hosting the version, or fix the source (its address, its
  secret). Events still failing once `retry-for` has passed are set aside as "fetch failed" with
  the last reason: `fcon data set-aside <route>` lists them. Raise `retry-for` or
  `fetch-time-limit` with `fcon settings` if the source is slow but healthy. A fetch or seal that
  fails for good (`fc.Fail`, a programming error, or a record breaking a `fail_version`
  dataset's shape) sets the failing record's events aside at once, "fetch failed" for a fetch
  and "invalid" for a seal, with the reason; the other events seal normally. A host that keeps
  crashing on an event sets it aside as "invalid" after `fetch-tries` attempts (7, about 3 h).
- **When to escalate:** events waiting while a hosting worker is alive and its log shows no seal,
  or seals that fail with an error naming the product.

### A sync by id waits

An operator's sync by id (the dataset's Sync by ID tab, `fcon datasets refresh`, or the API) shows
an answer for each id. An id that stays "Waiting" is an inbox event like any webhook's, sealed by
its slice's seal task with the trigger `manual`, ahead of scheduled work.

- **First checks:** the answers page says why it waits: "the flow reading it is switched off", "the
  source failed, tried again at …", or "the source is being asked". A route answered "paused until
  …" or "waits for approval" is not stuck: what was synced waits there, as any change does. The
  server's log has one line per sync (`fcon.syncing`), with the request id, the dataset and the number
  of ids, never an id.
- **What to do:** switch the flow on, or fix the source, as for "Events pile up in the inbox". An
  id still failing once the dataset's `retry-for` has passed is answered "Set aside", with the
  reason. Resume or approve on the route to let a waiting record go.
- **When to escalate:** an id waiting while the flow is on, a worker hosts its package and the log
  shows no seal of its slice.

### A record is set aside: "it kept changing while it was read"

Two reads of one record can overlap: a comparison and an event's fetch, say. When they disagree
and the hub can't tell which answer is newer, it keeps the copy it has and asks the source for the
record once more. The next answer is almost always newer, and wins. If the record changed again
during that fetch too, the hub waits and asks again: after 30 s, 2 min, 10 min, then every hour.
Once the dataset's `retry-for` has passed (7 days by default), it stops and sets the record aside,
as "fetch failed", with the reason "it kept changing while it was read: send its event again".
Until then, and after, the routes keep the copy they had: no copy the hub wasn't sure of is sent.

- **First checks:** `fcon data set-aside <route>`, or the route's Set aside tab, lists the record
  with that reason. The seal's log line counts the copies it was "not sure" of, and the server's
  log says "N records asked for again" for the dataset. A record that changes at every fetch (a
  counter, a "last seen" time) will keep doing this.
- **What to do:** once the record has stopped changing, have its system send its event again, or
  push an event naming its key with `fcon data push`: the hub fetches it, and the newest copy wins.
  Then dismiss the set-aside record with a reason. If the record is never quiet, ask the developer
  to leave the changing field out in the dataset's transform.
- **When to escalate:** many records set aside this way at once, or a record set aside that hasn't
  changed at the source: send the log lines (never a record's content) to the developers.

### A deployment took a dataset's webhooks or comparison away

A version without `pushes=` and `compare=` stops the dataset taking events by key. What was in
flight ends with a visible answer, never a wait:

- Events still waiting are set aside, as "fetch failed", with the reason "the dataset no longer
  takes events by key: sync the record again once its code takes them, or its next poll brings the
  change". A poll whose seal wasn't sure of a record fails, unsealed: "the read of `<dataset>` found
  records it could not settle, and the dataset no longer takes events by key to ask for them again:
  its next read reads them again". Its position stays, so its next poll reads them.
- Around such a deployment, a poll planned under the earlier version and a webhook's fetch or a
  comparison take turns on a slice: the read or seal task waits with "another read holds a slice
  of the dataset", then goes on by itself. A read left open by an event seal that no longer runs
  is cleaned up by the read it holds back. Each such wait spends a try, so one behind a read that
  never ends fails at last, saying so: look for a stuck worker holding that slice. A webhook's or a
  sync's seal counts the try against its events instead: once the dataset's `retry-for` has passed
  they are set aside, as "fetch failed", with the reason "a read of another way held its slice: sync
  the record again once that read ends".
- **What to do:** nothing, for the poll: its next run reads the records again. For the set-aside
  records, if the change was a mistake, publish a version that puts the lines back, then dismiss the
  set-aside records with a reason; their next change at the source comes with the next poll.

### A switch is refused because it takes `fetch` away

A pushed dataset's events only name their record once its source can fetch a record by its key,
so a version whose source can't would leave those events with nothing to read. `fcon switch`,
`fcon catalog record` and the Packages page refuse such a version, against the dataset's last
definition: "the source of `<dataset>` can't fetch a record by its key, as its last version could",
with "Keep `fetch` in the source, or put that data in a new dataset." Going back to an older version
without `fetch` is refused the same way, with "To go back, switch the flow off and publish a fix
that keeps `fetch`." A switch that was accepted but meets it when a worker takes it live fails at
once: "the switch could not be taken live: the source of ...".

- **First checks:** the refusal names the dataset. `fcon packages` shows the version still on.
- **What to do:** nothing is broken: the version on keeps running. Send the refusal to the
  developer, who keeps `fetch` in the source, or moves that data into a new dataset, and publishes
  a new version. To go back from a version that misbehaves, switch the flow off, and have the
  developer publish a fix that keeps `fetch`.
- **When to escalate:** a refusal for a source that does have `fetch` in the code: send the
  version and the dataset's name to the developers.

### A read says records "could not be checked"

A full read, or a pushed dataset's comparison, no longer deletes a record just because its list
left it out. It asks the source for each such record by its key, in the same read task: one found
is kept as read, one "not there" is deleted, and only then is the read sealed. Its task's log says
how it went:

- "1 record was missing from the list and could not be checked yet" (or "N records were"): the
  source failed for now, or ran past `fetch-time-limit`, for some keys. The task is tried again for
  those; a try is spent only when it stored no new answer.
- "N records were missing from the list and could not be checked: kept": after the last try, those
  records are kept as they were, and the read's other changes and deletes are sealed. The next full
  read asks for them again. The same happens when the checks waited for their budget three times in
  a row and stored no new answer in between: they end there rather than hold the read for ever.
- "N records were missing from the list and not deleted, as the source can't fetch a record by its
  key: kept": the source has no `fetch`, so a full read can delete nothing. `fcon check` warns of
  it (`full-read-without-fetch`).
- A record the source failed on for good, or said nothing about, is set aside as "fetch failed":
  "the record could not be fetched, it failed for good: ..." or "the source said nothing about the
  record when asked for it by its key". The record itself is kept.

- **First checks:** the run's page and its read task's log; the source's own health.
- **What to do:** a source that fails for now: fix it, or raise `fetch-time-limit` with
  `fcon settings` if it is slow but healthy; the next full read checks what was kept. A source
  without `fetch`: ask the developer to add `fetch(ctx, keys)` to the source if deletes matter.
  A large mass delete is
  checked over several budget windows: the read waits for its budget, keeps what it stored, and
  seals every delete in one version, which then waits for approval as any mass delete does.
- **When to escalate:** the same records "could not be checked" run after run while the source
  answers them elsewhere: send the read's log to the package's developer.

### A comparison is refused: `comparison-without-fetch`

Without `fetch`, nothing can settle which of a comparison's copy and an event's is newer, so pushed
data is never compared on a schedule by a source that can only list. `fcon check` refuses such a
flow: "the flow `<flow>` compares the pushed dataset `<dataset>` on a schedule, and its source can't
fetch a record by its key", with "Add fetch(ctx, keys) to the source, or take the flow's schedule
away." A package published before this check, or a flow an operator gave a schedule, fails each
scheduled run's plan for good in the same words. Its events go on being sealed and delivered.

- **First checks:** `fcon runs --flow <flow>` shows the failed runs; the flow's `schedule` in
  `fcon settings` says whether it is the code's or an operator's.
- **What to do:** an operator's schedule: `fcon settings clear <flow> schedule --reason "..."`.
  The code's: the developer adds `fetch(ctx, keys)` to the source, or takes the schedule away, and
  publishes a new version. Nothing is lost meanwhile: the events carry the changes.
- **When to escalate:** the refusal for a source that has `fetch`: send the flow's name and version
  to the developers.

### A dataset's full comparison doesn't run, or runs at the wrong time

A polled dataset that declares `compare=` is compared in full on its own schedule, the dataset
setting `full-comparison-schedule` (#207). Its runs are marked "comparison" in `fcon runs` and on
the flow's runs page, and are counted apart from the polls: a long comparison doesn't hold back the
next poll, and a poll doesn't hold back a comparison.

- **First checks:** the dataset's page, Triggers: the Full comparison row shows the schedule in
  force, "Off" when it is switched off, and whether the dataset's code or an operator set it. The
  flow's own `on` and `paused-until` stop its comparisons too. Then "A flow doesn't run on its
  schedule" above.
- **What to do:** set another schedule, or `none` to switch it off, on the dataset's Settings page
  (or `fcon settings set <dataset> full-comparison-schedule "..." --reason "..."`); clear it to go
  back to the code's.
- **Refused: "the dataset `<dataset>` declares no full comparison".** Only a dataset whose code
  gives `compare=Compare(schedule=...)` has this schedule; a pushed dataset is compared on its
  flow's schedule. Clearing is always allowed.
- **When to escalate:** comparison runs on a schedule the Triggers row doesn't show: send the
  dataset's name and `fcon runs --flow <flow>` to the developers.

### A check refuses `webhooks-without-fetch` or `comparison-without-list-or-fetch`

A webhook on a polled dataset is only a notice to fetch the record by its id, and a full
comparison lists every record and asks the source for those it no longer lists. `fcon check`
refuses `pushes=` on a source without `fetch(ctx, keys)`, and `compare=` on one without `list_all`
and `fetch`; a plan of a comparison run whose source lacks them fails for good in the same words.
The developer adds the calls named, or takes `pushes=` or `compare=` away, and publishes again. The
poll goes on meanwhile.

### A read fails: "the source's list is incomplete"

When a full read's list leaves records out, the hub asks the source for them. If more than 50 of
the first 100 it asks for are still there, the list can't be trusted, and the read fails for good:
"the source's list is incomplete: 73 of the first 100 records it left out are still there. Nothing
was changed. Check the source, then run it again." Nothing of the read is kept: no record is
changed or deleted, and its run fails.

- **First checks:** the run's page shows the failure. Look at the source: a list cut short by a
  page limit or a time-out, a filter, missing rights on part of the data, a replica still loading.
- **What to do:** fix the source or the connection, then let the flow's next run read it again:
  a failed run is final. Fewer than 100 records left out are never judged this way: each
  is believed only for its own record.
- **When to escalate:** the source's own list is complete, yet the read keeps failing this way:
  send the read's log to the package's developer.

### A read fails: "the package was built with an earlier fcon-sdk"

A package built with an earlier fcon-sdk sends each answer about a record apart, so when the source
answers one record twice (deleted, then given again, say) the hub can't tell which came last, and
the older answer could win. For a dataset whose source can fetch a record by its key, the hub
refuses every block from such a package before writing any of it, and the read fails for good:
"the package was built with an earlier fcon-sdk, which can't say which answer of a record came
last, and its dataset's source fetches: install the package again with a newer fcon-sdk". Nothing
of the read is kept. Datasets whose source can't fetch keep working with the old package.

- **First checks:** the run's page shows the failure and names the dataset; `fcon packages --env
  <name>` shows the version on.
- **What to do:** the developer updates the project's fcon-sdk, raises the package's version and
  builds it again (`fcon build`, which writes `dist/<package>-<version>.fcon`), then hands the file
  to the administrator, who publishes and installs it (`fcon publish <file> --env <name>`, then
  `fcon install <package> <version> --env <name>`) and switches to it if it is not on yet
  (`fcon switch <package> <version> --env <name> --reason "<why>"`). The next run reads the
  dataset again.
- **Pushed events refused this way are not tried again.** A seal of pushed events refused this
  way fails for good with no one record to blame, so every event it had taken is set aside as
  "invalid", with this reason; installing the newer package doesn't bring them back.
  `fcon data set-aside <route>`, or the route's Set aside tab, lists their records. Once the
  newer package is on, push an event naming each one's key again (`fcon data push <dataset>
  <file>`), or have the source's system send them again: the hub fetches each record, and the
  newest copy wins. Then dismiss the set-aside records with a reason.
- **When to escalate:** the refusal for a version built with the newer fcon-sdk: send the version
  and the dataset's name to the developers.

### Webhooks are refused

A source's system sends its events to `/hooks/<dataset>`, signed with the webhook's secret. Every
request the hub can't verify is answered 401 `not-signed`, whatever the reason, so the sender
learns nothing; the reason is only in the server's log.

- **First checks:** the `fcon.webhooks` log lines name the dataset asked for, the request id and
  the reason: no such dataset or not fed by events, no webhook secret in its code, the secret not
  set (or not openable with this server's `FCON_ENCRYPTION_KEY`), or a missing or wrong signature.
  A 413 is a request over 1 MiB; a 400 names the event, by its place, the hub could not take.
- **What to do:** set the secret on the dataset's source's connection
  (`fcon connections set-secret <connection> <secret>`), the same value the sender signs with;
  check the sender signs the exact body with HMAC-SHA256 into `X-Fcon-Signature: sha256=<hex>`.
  A secret that clashes with a connector's secret of the same name is never given to that
  connector's tasks: rename one of them in the code. Two datasets on one connection can't share
  a webhook secret: recording the catalog refuses it (`shared-webhook-secret`).
- **Rotate the secret** (set a new value at the sender and with `set-secret`) when a webhook moves
  to another dataset, or takes a secret a connector's tasks were once given: deliveries signed with
  the old value would otherwise still be taken.
- **When to escalate:** refusals for a bad signature while the sender and the hub hold the same
  secret: send the log lines (never the secret) to the developers.

### A period of a waiting flow stays waiting

A flow that waits for its data (`fc.Ready`) starts once per period and value of its split field,
when every dataset it names is read through the period, or delivered through it to a route.

- **First checks:** the dashboard's Readiness page, or `fcon readiness <flow>`, lists the periods
  with their state and what each waits for: a dataset not yet read through, a route not yet applied,
  "switched off", or the readiness interval. A dataset fed by events also waits for its quiet time
  and for its events still in the inbox.
- **What to do:** read the missing dataset, or fix the route the period waits for. A period that
  will get no more data (a shop closed for the day) is closed by hand:
  `fcon readiness close <flow> <period start> [--split <value>] --reason "..."`, audited.
- **When to escalate:** a period whose datasets were read after its end and still waits: send
  `fcon readiness <flow> --json` to the developers.

## Backups and a restore to a point in time

Everything Feather Connect keeps is in its Postgres database: what flows read, the deliveries,
users, settings, secrets (encrypted) and the audit log. The containers hold nothing
([deploy.md](deploy.md)), so a backup of that database is a backup of the product. The targets
(`docs/requirements.md` Q-05): at most 5 minutes of data lost, and at most 1 hour to restore. A
restore nobody has tried does not count: [the drill](#the-restore-drill) runs before production
starts and before each release.

### Backing up

Choose one of two ways.

**The host's own point-in-time backups**, on a managed Postgres:

- Switch on its point-in-time restore (often called PITR or continuous backup), not only daily
  snapshots: a snapshot alone can lose up to a day.
- Keep at least 7 days, longer if a mistake can go unnoticed for longer: a point older than what is
  kept can't be restored.
- Check how much the host says it may lose (how often it uploads its WAL): 5 minutes or less.
- A restore makes a new database server, with its own address; the old one stays as it was. Choose
  Postgres 18 for it too.

**Your own: `pg_basebackup` and WAL archiving**, on a Postgres you run:

- In `postgresql.conf`, then restart Postgres:

  ```ini
  wal_level = replica
  archive_mode = on
  archive_command = 'test ! -f /archive/%f && cp %p /archive/%f.part && mv /archive/%f.part /archive/%f'
  archive_timeout = 300
  ```

  - `archive_command` must succeed only once the file is stored, and never replace a file already
    there: the example copies under a temporary name, then renames. `/archive` is storage apart
    from the database server: another disk on another machine, or a bucket through a backup tool
    for Postgres (pgBackRest or WAL-G, for instance), which also writes each file safely to disk.
  - `archive_timeout = 300` sends the current WAL file to the archive at least every 5 minutes
    while anything changes: a server lost outright loses at most that (Q-05), as long as archiving
    keeps up. Never more than 300.
- Check the archiving: `SELECT last_archived_wal, last_archived_time, failed_count, last_failed_time
  FROM pg_stat_archiver;`. While archiving fails, Postgres keeps the WAL, and its disk fills up.
- A base backup every day, as a user with the `REPLICATION` right (`pg_hba.conf` needs a
  `replication` line for it), into a folder of its own on the backup storage:
  `pg_basebackup -h pg.example.internal -U backup -D /backups/base-2026-12-27 -X stream --checkpoint=fast`.
  A restore replays every WAL file since its base backup, so a daily one keeps the replay short.
- Keep the base backups and the archive for the same number of days (at least 7). A base backup is
  useful only with every WAL file from its start on: delete an old base backup together with the
  WAL files before the oldest one kept (`pg_archivecleanup`).
- Keep the backups and the archive apart from the database server, on another machine and ideally
  in another place: a backup on the server's own disk is lost with it.

**Keep the encryption key apart from the backups.** `FCON_ENCRYPTION_KEY` is not in the database,
and a restored database's connection secrets open only with the key that sealed them. Keep a copy
of the key where the backups are not ([deploy.md](deploy.md#the-settings)): a backup with its key
gives away every secret, and a backup without any copy of its key means setting every secret again.
After the key was changed, a backup from before needs the old key too
([Changing the key](#changing-the-key-secrets-are-encrypted-with), step 6).

### Restoring to a point in time

When a mistake changed or deleted data (a wrong `DELETE` by hand, a bad bulk change), restore to
just before it; when the database server is lost, restore to the latest time. Always into a new
server: the old one stays untouched until the restored one is checked, so you can go back.

1. **Find the time just before the mistake, in UTC.** The audit log (Administration, Audit log)
   dates every change the product made; a change made by hand in SQL is only in Postgres's own log,
   if it logs statements. When unsure, choose earlier. Every change after the point is lost.
2. **Stop the product writing to the damaged database**, so nothing more is read or sent from it:
   `docker compose -f deploy/compose.yaml stop worker server` (on a cloud host, stop its service).
   The site answers with an error until step 6.
3. **Restore into a new server.**
   - With the host's backups: restore to that time, as a new Postgres 18 server. Note its address.
   - With your own: on a new machine or an empty data folder, with Postgres 18:
     1. Copy into the empty data folder the newest base backup taken *before* the point. The
        folder belongs to the user `postgres`, mode `0700`.
     2. Add to its `postgresql.conf`:

        ```ini
        restore_command = 'cp /archive/%f %p'
        recovery_target_time = '2026-12-27 14:29:00+00'
        recovery_target_action = 'promote'
        archive_mode = off
        ```

     3. Create the empty file `recovery.signal` in the data folder.
     4. Start Postgres. It replays the archive up to the point, then takes writes: its log ends
        with `archive recovery complete` and `database system is ready to accept connections`, and
        `SELECT pg_is_in_recovery();` answers `f`. If it stops with `recovery ended before
        configured recovery target was reached`, the archive lacks WAL up to the point: check
        `pg_stat_archiver` on the old server, copy what is left in its `pg_wal` folder into the
        archive, and start again from the copy of the base backup.
4. **Point the product's commands at it and check.** With `FCON_DATABASE_URL` and
   `FCON_MIGRATION_DATABASE_URL` set to the new server's addresses and the same
   `FCON_ENCRYPTION_KEY` as before (and `FCON_ENCRYPTION_KEY_PREVIOUS`, if a backup needs it):
   - `fcon db status`: nothing waiting. A point from before an upgrade ran shows it waiting:
     `fcon db upgrade`.
   - Start one server on it that only you reach, such as `docker run --rm --env-file restored.env
     -p 127.0.0.1:8081:8080 fcon:local` on the machine, and check that
     `http://127.0.0.1:8081/readyz` answers `ready`. Stop it afterwards.
   - Check what came back and what is gone: what the mistake changed is back (`fcon users list`,
     `fcon data deliveries <route>`, as fits the mistake); every change after the point is gone.
     The old database's audit log lists the changes the product made after the point
     (`SELECT created_at, created_by, table_name, action, reason FROM fcon.audit WHERE created_at >
     '<the point>' ORDER BY created_at;` on the old server): make again by hand those that must
     stay.
5. **Deal with what was sent after the point** (next section) before the workers start.
6. **Switch the site over.** Set `FCON_DATABASE_URL` and `FCON_MIGRATION_DATABASE_URL` in
   `deploy/.env` (or the host's settings) to the new server, then
   `docker compose -f deploy/compose.yaml up -d`. `https://connect.example.com/readyz` answers
   `ready`. Keep the old server, stopped, until you are sure; then remove it.
7. **Back up the new server.** Switch archiving on for it as before and take a base backup at
   once; with a host, check that backups are on for the new server, which may start without them.

### Deliveries sent after the restore point

The restored database does not know what happened after the point; the destinations do. Look at
each route before the workers start, with the destination's owner when in doubt:

- **Deliveries applied after the point** are at the destination, but the restored ledger shows
  them still waiting, or not at all. A waiting one is sent again when the workers start. Each
  block carries an idempotency key, the delivery's id with the block's number: a destination that
  uses it takes a block sent again as already done; one that does not may get it twice.
- **What was read after the point** is gone from the hub, so a destination may hold newer data
  than the hub. The next read of each source brings the hub up to date, and its deliveries carry
  the source's current data.
- **The tools:** `fcon data deliveries <route>` lists a route's deliveries; `fcon data skip
  <delivery> --reason "..."` stops one that must not go again; `fcon data replay <delivery>
  --reason "..."` sends a kept version again to a destination that lost it (refused while a newer
  version of the slice is waiting, applying, applied or being undone there, and while a newer one
  failed, or waiting again after a try, may have written there with nothing recorded: in the slice,
  or in any slice on a route that sends one slice at a time. Retry that one, or check the
  destination and skip it, then replay); `fcon data reverse <delivery>
  --reason "..."` undoes an applied delivery, on a route whose destination can undo it. On a route
  that sends one slice at a time, only the route's last applied delivery, whatever its slice, is
  undone, and none while another delivery is being sent or undone: the refusal names that one; wait
  for it, or undo the later one first. No command decides this for you.
- **Lost versions** (R6.9): a version whose stored data a restore took away should be marked
  lost, with its deliveries, rather than skipped. The command that finds them comes with #222;
  until then the drill leaves them out, and it checks them once #222 lands.

### The restore drill

- **When:** once before production starts, before each release (the release checklist, in the
  `AGENTS.md` § Project), and after a change to how backups are made.
- **What it does:** it rehearses the own-backups way above on this machine, with Docker: a
  Postgres 18 archiving its WAL (`archive_timeout` 10 s, to wait less), the product's database made
  with the one-time SQL and `fcon db upgrade`, users added with `fcon users add`, a base backup,
  more users, the restore point noted, then the mistake (users deleted by hand) and one more user.
  It restores a scratch Postgres from the base backup and the archive to the point, runs
  `fcon db status` and `fcon server` on it, and checks: no upgrade waiting, `/readyz` ready, the
  users from before the point there (those the mistake deleted included), the one added after it
  absent. Lost versions are left out until #222 (above).
- **How:** in a checkout, on Linux, with Docker running and the image `postgres:18` already there
  (`docker pull postgres:18` once): `uv run scripts/restore_drill.py`, or with `--json` for the same
  report as JSON. It takes about half a minute. Its containers and volume carry the label
  `fcon-restore-drill` and are removed at the end, after a failure or Ctrl+C too; it touches no
  other container or database.
- **Reading it:** each step with its seconds; the steps marked `(restore)` add up to the restore
  time, from starting the restore to the server ready, beside Q-05's hour. The data-loss window is
  the time between the last change before the mistake and the restore point; a server lost outright
  also loses the WAL not yet archived, at most `archive_timeout` while archiving keeps up (the
  drill waits for it; production's `pg_stat_archiver` shows it). Then each check, `pass` or
  `FAIL`, and the result. Exit code 0 when every check passes, 1 when one fails, 2 when the drill
  could not finish.
- **Recording it:** post the whole output with the date and the commit: the first run as a comment
  on issue #128, later ones on the release's pull request. A restore time much longer than the last
  run's is worth a look before the release.
- **Production's own figures:** the drill's database is small and on one machine, so its times show
  that the steps work, not how long production's restore takes. Before production starts, also
  restore production's own backup once into a scratch server (steps 3 and 4 above, without
  switching the site) and post that time too: it is the one Q-05's hour is about.
- **If it fails:** exit code 2 names the step and why: Docker not running, or `No such image:
  postgres:18` (pull it). Exit code 1: a check failed; the guide or the product has a gap. Don't
  release: open an issue with the output. A drill killed outright (not with Ctrl+C) can leave its
  containers: `docker rm -f -v $(docker ps -aq --filter label=fcon-restore-drill)` and
  `docker volume rm $(docker volume ls -q --filter label=fcon-restore-drill)`.

## Alerts

None yet. Each alert a change adds gets an entry here: what it means, who is affected, first
checks, what to do, and when to escalate.
