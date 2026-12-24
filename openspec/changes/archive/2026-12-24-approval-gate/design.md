## Context

Issue #171 is the agreed design (owner, 23-Dec-2026); this change builds its points 1 to 11. Today a
route's `approval` holds whole deliveries (`delivery/making.py`), before anything is known of their
changes. A deliver task then sends each block to the package host in one `deliver` frame, which runs
the route's transforms and writes at once (`boundary/host.py`), so nothing can look at a change
between the two. `holds.hold_records` takes records out of a delivery, but nothing calls it.
Approving re-reads the source record and transforms it again.

```mermaid
flowchart LR
  worker["Worker: a deliver task"] -- "1. shape: the block's changes" --> host["Package host:<br/>transforms, precondition,<br/>current values"]
  host -- "2. pieces, preconditions,<br/>current values" --> worker
  worker -- "3. judge (fcon_sdk.core.gate),<br/>keep what waits" --> pg[("Postgres: holds,<br/>kept changes")]
  worker -- "4. deliver: the pieces that go" --> host
  host -- "5. write" --> dst["Destination"]
  approver["Approver: fcon holds"] -- "show, approve, reject" --> pg
```

## Goals / Non-Goals

Goals: the gate and its modes, the rules, the mass-delete limits, the designer's policy and
precondition, the operator's overrides and their reset, current values, kept changes, deciding all or
part of a hold, the same gate in the in-memory engine.

Non-goals: pages, the 7-day preview, the view of what was sent (the next changes of #171); emails
(#127); the dataset's own `delete_cap` on the server (#164).

## Decisions

### 1. A judged block crosses twice: `shape`, then `deliver` with its pieces ready

The worker sends a block in a new `shape` frame. The host runs the transforms, drops the deletes of a
destination that skips them, naming them so the ledger records them as skipped (as the in-memory engine
does; this settles #146), and answers with
the numbered pieces and what the precondition said of each. The worker judges them, commits what
waits, and sends the rest in a `deliver` frame marked `ready`, whose pieces are written as they are.
The rules run in the worker, so package code can't skip a limit the operator set; only the
precondition is the package's word.

Two things must survive the crossing that today never leave the host. Pieces cross **unmasked**, since
they are what will be written; the worker masks what the ledger and the logs keep. And a field a piece
**doesn't have** stays absent: the encoding gives every record every column, so each piece also carries
the names of the fields it lacks, or a connector would overwrite a stored value with nothing.

A delivery that needs no judging keeps today's single frame: a route set to no approval with no
required rule, or one with only the mass-delete guard and fewer changes that could be deletes than the
smallest number (its stored deletes, and every upsert too when it has transforms, since one may answer
`Delete()`).

Rejected: judging inside the host, between transform and write (one frame, but package code could
bypass the operator's limits, and what waits would be known only after the write); always two frames
(every small delivery pays for a gate it can't trip).

### 2. What needs the whole delivery is judged before its first write

A mass delete, a rule that holds its group or the delivery, and every route that replaces slices need
the whole delivery seen first: judged block by block, the first blocks would be gone. Such a delivery
is shaped once in full before anything is sent, and its verdict kept on the delivery with a fingerprint
of the policy it was judged under, so a resumed attempt doesn't judge it again, unless the policy has
changed since. A delivery an approver approved is never judged again. Other rules are judged block by block, in one pass.

A mass delete is counted in source records, not split pieces, and only deletes that would be sent: not
those of keys the route never received, nor those a destination skips. What the destination has is the
route's cross-references of the slice's keys, those deleted aside. A route that replaces slices never
marks a removed key there, and a record its transform leaves out is removed too. So for it the keys of the
pieces shaped now are compared with the keys its last applied delivery of the slice sent, read from the
ledger's answers. When those have expired, how much would go is not known, and the delivery waits,
saying so; a slice never delivered before has nothing to lose.

Rejected: a running count that stops at the limit (up to 100 records gone first); the version's stored
count of deletes alone (misses `Delete()`, counts deletes that do nothing).

### 3. What waits is kept as it would be sent, and an approval sends that copy

Each waiting piece is kept: change id, operation, key, record and its absent fields, what the
destination had and how that is known, the rule, and the group. The pieces go in zstd Parquet blocks,
`fcon.kept_change_block`, written set-based like `delivery_answer`; a `waiting_record` row per piece
points to its block and row. The group's value is record data, so rows carry only its digest.

- **Records taken out** (a hold of records): approving makes a `released` delivery with the content
  `kept`, one piece per **change id**, so both lines of a split order go. The stale-overwrite guard
  stays: a piece older than what the route holds is replaced.
- **A whole delivery**: the worker shapes and keeps all of it, then moves the delivery from `applying`
  to `held`, a new move; the attempt ends `held`, spending no try, and the task ends done. Approving moves
  it to `waiting` with its hold named as approved and a new task, and it sends the kept pieces, not judged
  again. It keeps its own content and block kind (`kept` is for released deliveries only), so a slice's
  replacement is still sent as complete. So `every-delivery` holds appear when the delivery is first
  tried, not at the seal as today, and changing the mode no longer moves waiting deliveries to `held`:
  the first try judges them. A hold made before this version has nothing kept: approving it has it
  shaped and held once more, now with its changes to see. Rejecting skips it, as today, and an attempt
  that ended `held` doesn't count as one that may have sent something, so no catch-up is made.

A kept block is deleted once every piece in it is rejected or replaced, or its delivery has ended for
good (applied, skipped, superseded, reversed or lost), never when it is merely approved: a paused or
retried delivery still needs it. A piece holding one of the connection's secrets can't be kept without
storing the secret, so its record is set aside, saying so; on a route that replaces slices, where a record
left out would be deleted, the delivery fails instead, saying why.

This changes #31 point 9 ("never copy it") and adds to convention 14's exceptions, so it is ADR 0049.

Rejected: transforming again and holding again when the result differs (an approver may never finish);
a JSON column per waiting record (it puts personal data in the audit log).

### 4. A route that replaces slices waits whole, whatever matches

Left out of a slice's replacement, a held record would be deleted at the destination. So on such a
route any match holds the whole delivery, and `every-record` and `by-group` act as `every-delivery`.
The settings say so when they are shown.

On every route, a whole delivery that waits holds back the later ones of its slice (owner, 23-Dec-2026), by
the order deliveries of a slice already keep. A corrected price list so waits until the wrong one is rejected.

A slice left with no records sends one empty complete block, as the in-memory engine does. Today it
sends none, so approving the removal of a whole slice would remove nothing (#149 point 1).

Rejected: refusing those modes (a policy shared by several routes would fail on one of them); sending
the destination's old value in the held record's place (it writes a value nobody sent).

### 5. A rule is one line of text, the same from the flow and from the operator

A route's rules are settings named `approval-rule.<name>`, each one line in a small fixed grammar:
`price moves over 30%`, `price moves over 5.00`, `price below 1.00`, `price above 9999`, `unit changes`,
`any new`, `any update`, `any delete`, `flow code` (the precondition of that name), or `off`; each may end
in `, hold group` or `, hold delivery`. The mode and limits are ordinary settings: `approval`
(`exceptions`, `every-record`, `every-delivery`, `by-group`, `never`, `watch`), `approval-group` (`slice` or
a field), `mass-delete-number`, `mass-delete-share`, `mass-delete-when` (`either`, `both`),
`mass-delete-least`, `hold-alert-after`. `always` and `per-record` stay accepted for `every-delivery` and
`every-record`. Defaults: `exceptions`, `slice`, 100, 10%, `either`, 10, `1d`.

The operator's value goes over the code's, `clear` goes back, each change is audited. Setting names come
from a fixed list today, so the settings learn one open family, `approval-rule.`, on routes: reading,
checking, listing and showing them. An operator adds a rule by setting a new name.

A required rule, mass-delete limits included, is in the definition. Setting it is taken only when it is
at least as strict, and when a delivery is judged **the stricter** of the flow's and the operator's
applies, so a new version that asks for more is never undercut by an older override.

An operator's `flow code` line lapses when the flow has no precondition of that name any more: deliveries go on
by the other rules, and the settings say so (owner, 23-Dec-2026).

Rejected: one JSON setting for the whole policy (an operator retypes everything to change one limit, and
the audit shows a blob); a table of rules of its own (a second way to override and reset values).

### 6. Current values: an optional method of a destination, read for what is compared or waits

`Destination.current(ctx, changes)` answers with the record the destination has for each change it can,
None for one it lacks. The worker asks through a `current` frame: before judging, for a block with a
rule that compares; after it, for the changes that wait and have none yet, so an approver sees the
destination's own value whatever held the change. Before judging, a failed read is a passing error: the
delivery is tried again and nothing is sent. After it, the hold shows the last value sent, and says so.
Without the method, the last value sent is read from the ledger's answers, through the cross-reference's
delivery. With neither, a rule
that compares holds the change of a record the destination has. It lets go a record that is new there, and
a change that doesn't send the rule's field, whose value there stays as it is (owner, 23-Dec-2026); `any new`
holds new records. On a route that replaces slices a field not sent is cleared, so it counts there as sent
empty, and waits. The Postgres connector reads a block's
keys in one query; a test kit check proves that `current` changes nothing.

Rejected: extending `find` (it answers whether one change was sent, one at a time); judging on the last
value when the read fails (a decision on a value that may be wrong).

### 7. Holds are committed before the write, and found again on a retry

The transaction that keeps a block's waiting pieces commits before its `deliver` frame. A resumed
attempt leaves out the change ids already taken out of the block, so nothing is held twice and nothing
held is sent.

**What follows a waiting change waits behind it** (owner, 23-Dec-2026). Before a block is shaped, the changes
whose source key waits for approval on the route are taken out, as children without their parent are: a
`waiting_record` that waits for `earlier`, pointing to the record in its version, not transformed or kept.
After shaping, so are the pieces of a group that waits. When the change in front is decided, what is behind
it goes in one `released` delivery with the content `records`, through the transforms and the gate as any
delivery. Slice order puts it after the approved one, and if that one waits again, so does this. Of several
behind one record the newest goes and the others are recorded as replaced: the rule `release` has today.
A mass delete's own counts leave out what waits behind.

Rejected: the newer change replacing the waiting one (first agreed: the owner prefers strict order per record
and set); sending each change behind in turn (it writes values already out of date).

A delivery whose records wait finishes with its counts, so the slice goes on. Records waiting for a
parent are taken out first, as today, and judged when released. A child doesn't pass its route's
`parent-wait-limit` while its parent waits for approval.

A record set aside as rejected waits for approval again when someone sends it again, whatever the mode.
The set-aside row of any record sent again is closed as replaced once its change waits, so it is never
left retrying. The reason such a change waits is "was rejected before, and sent again".

### 8. An approved change goes in its original order, and only over the value the approver saw

A `released` delivery of kept pieces sends them in the order of the delivery, block and row they were
taken from (today's are read in key order). Released deliveries of a slice go by commit number, as every
delivery does. An approved change never waits for an older one of **another** record that nobody has
decided, or one undecided record would hold up good ones; later changes of the **same** record or group wait
behind it (decision 7). A child still goes after its parent.

Where the destination can be read, each approved piece's current value is read again just before its write
and compared, in the fields the piece sends, with the one kept for the approver:

| The destination now | What happens |
|---|---|
| as the approver saw it | sent |
| already as the piece would make it | recorded as already current, nothing sent |
| anything else | not sent; it waits again, with the new value and the reason "changed at the destination since it was approved" |

For a whole delivery, one such record sends the whole back to wait. A failed read is a passing error.
An approved delete sends no fields, so it goes while the record is still there, whatever its values are now; and a
group waits within its slice, as order is kept: the same department in another store goes (owner, 23-Dec-2026, as
built). A value known only as the last one sent is compared like one that was read.
A change made in the moment between the read and the write is not seen: closing that gap needs a
destination that writes only over a given version, which few offer. Where the destination can't be read,
only the hub's own newer changes are known, and an approved change older than one of those is replaced.

Rejected: sending whatever was approved (it overwrites a value the approver never saw); making every
approval wait for all older ones of the slice (one undecided record would stop the store).

### 9. Deciding part of a hold

A hold of records stays `waiting` until each is decided. `decide` takes an optional rule or list of keys
and the hold's row version; each part approved makes one `released` delivery. A whole delivery is decided
whole. By group makes one hold per group; the other modes one per delivery. The list of deliveries shows a
held one's own reason, whatever the route's mode is now.

A reason is needed to reject; to approve a delete or anything the mass-delete guard held, a slice's
replacement included; and in a protected environment.

A flow's own test decides with the in-memory engine's `approve` and `reject`: an approval there needs no reason, even
for deletes, and the deletes the dataset's `delete_cap` stopped can't be approved, as that limit is not the route's
(owner, 23-Dec-2026).

On the command line: `fcon holds show <hold>` and `fcon holds approve|reject <hold> [--rule <name>] [--key <key>]...
[--reason <text>]`; without a rule or key, all of it. With `--json`, `show` answers `{"hold": {…, "behind", "changes":
[{"key", "op", "rule", "why", "current", "current_is", "record", "behind"}]}}`: `current` is what the destination
has, `current_is` says how that is known (`read`, `last sent` or `not known`), `record` what would be sent (null for a
delete), and `behind` how many later changes wait behind it, every one counted. An approver who may not see personal
data gets no values: `current`, `current_is` and `record` are null, and `why` is the rule's own text, such as
`price moves over 30%`.

A hold can grow while its delivery is still judged, so `show` also gives the hold's `row_version`, and its text ends
with the commands that decide the hold as it was shown, `--as-shown <row_version>` included. With it, a hold that
changed since is refused as changed, and nothing is decided; without it, what waits now is decided. The approval
pages always send it.

A hold is shown a page at a time, 200 changes a page, paged by where each is kept (convention 14). The approver
may approve all of it without opening every page, so `--as-shown` and the approval pages decide every page
(owner, 24-Dec-2026). For that, every page says how much the hold holds: its changes in all, of them how many
are new, updates and deletes, and how many pages (`totals` in the JSON: `changes`, `new`, `updates`, `deletes`,
`pages`). The decision's confirmation says the same totals, and so does its audit record, so what an approver
approved unseen is on record. A change is new when the destination lacks it as far as known, a delete when it
removes the record (one a slice's replacement leaves out included), and an update otherwise. They are counted
without reading the kept blocks: each waiting record carries its kind, and each kept block how many of each kind
it holds, both written as they are kept.

## Threats

- **An approver without the personal-data right** reads records through a hold: `show` gives them keys
  and rule kinds only, by the one rights check (ADR 0016); an API test for each right.
- **A user of another tenant** asks for a hold by its id: not found, as every read is in the caller's
  tenant; a cross-tenant test.
- **A package** tries to skip the operator's limits: the rules run in the worker on the pieces that will
  be written, and the `ready` frame holds only those. It can still write what it likes in its own
  `write`; package code is trusted with its destination, as today.
- **An operator** loosens a required rule: refused and audited.
- **Two approvers** decide at once: the hold's row version; the second is told it was decided.
- **Secrets and records in logs or the audit log**: neither rule texts with values nor kept records are
  logged or audited; a test reads both after a hold.

## Undoing it

The migration only adds. An operator sets `approval` to `never` on a route to switch its gate off at
once. The version before this one still runs on the new tables: it ignores the kept changes, so decide
waiting holds before going back; `docs/runbook.md` says so.

## Risks

- The mass-delete guard looks at one delivery. A store emptied by many small deliveries, such as one
  delete per event, doesn't trip it (put to the owner).
- A route with transforms and more changes than the smallest number is shaped twice in the default mode.
  To be measured on a slice of 100,000 records (#185, moved there by the owner, 24-Dec-2026); if it costs more than a quarter of the delivery's
  time, the counting pass is limited to routes whose transforms have answered `Delete()` before.
- A held first load of a large slice under `every-record` writes a waiting row per record. The same
  measure covers it, and the docs advise `every-delivery` for a first load.
