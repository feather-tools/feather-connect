## Why

The newest version of a record must always win (Q-19). Issue 164 lets one dataset be polled, pushed
to, compared in full and synced by id at once, so two reads of one record will often run side by
side. The hub can't tell which of two reads is newer: whichever is sealed last wins. It stays right
today only by never letting two reads of a slice run together, so a pushed dataset's events wait
until its scheduled comparison ends, up to an hour for a large source, where Q-01 asks for 30 seconds.

And a full read deletes whatever it didn't find. When a list comes back incomplete, thousands of
records that still exist are taken as deleted.

This change is issue 206, the second of the issue's four parts. It gives the hub a safe way to order
two reads, delivers events while their own dataset is compared, and makes the source confirm each
delete (R3.34). It follows 205 (Postgres fetches by key); 207 and 208 build on it.

What people get: an event reaches its destinations within seconds, comparison or not; an older copy
never overwrites a newer one; and a record is deleted only once its source says it is gone, so an
approver is never shown a false mass delete.

## What Changes

- **Each read gets tickets**: a number when it asks the source and one when it has the answer, from
  one counter in the database. No clock is compared. The hub keeps the last read's tickets with
  each record.
- **The newest read wins**: a read clearly later than the kept one is taken, a clearly older one is
  left out. When the two overlapped and disagree, the hub asks the source for that record again.
  The same holds for a record one read found gone.
- **A full read deletes nothing by itself**: the hub asks the source for each record the read lacked, by
  its key. Only "not there" deletes. The checks stay within the call budget and go on where they stopped.
- **An incomplete list is found out**: when more than 50 of the first 100 answers say a record is still there, the read fails, saying so, and nothing of it is kept.
- **BREAKING for a connector that can't fetch by key**: its full reads no longer delete. They count and
  log the records they lacked, and `fcon check` warns, saying how to add `fetch`.
- **Events no longer wait for a comparison**: a slice can be compared and take events at once.
- **Asking again is bounded**: a record that keeps changing while it is asked for waits longer each
  time, then is set aside, saying so.
- **BREAKING for one kind of dataset**: a pushed dataset can be compared on a schedule only when its
  source can also fetch one record by its key. `fcon check` refuses any other, saying what to add.
  A package published before this keeps taking its events; its scheduled comparison fails, saying why.
- **BREAKING for a package switch**: a switch to a version that takes `fetch` away from a pushed dataset is refused,
  saying to keep `fetch` or to put that data in a new dataset.
- **A killed command no longer holds a slice for good** (202, item 2): the next read frees it once the
  command has been silent for five minutes.
- **A developer's changes-only read from the command line is refused** when another read of the
  dataset was kept since it began: "read again".
- Three ADRs: 0053 (tickets), 0054 (reads of one slice side by side, superseding 0024) and 0055 (only the
  source's answer deletes).

Not in this change: polls beside a comparison and webhooks on a polled dataset (#207); sync by id and
force push (#208).

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `events-and-readiness`: an event is delivered while its own dataset is compared; the newest copy
  of a record wins; a record the hub isn't sure of is asked for again; a scheduled comparison needs a
  source that can fetch one record.
- `stored-data`: a command-line read overtaken by another is refused.
- `running-work`: a full read run by a worker asks the source for each record it lacked before deleting it.
- `project-commands`: the check warns of a full read whose source can't fetch one record.
- `package-switch`: a switch that takes `fetch` away from a pushed dataset is refused.

## How we will know it is broken

- **Logs** (with the tenant, task and dataset, never a key or a record): each seal counts the records
  left out as older and those asked for again; each full read counts the records it lacked, those still
  there, those gone, and those the source gave no answer for. A comparison refused for want of `fetch` says so.
- **Measures**: the inbox shows the records waiting to be asked for again, as it does events.
- **Alerts**: none new. `docs/runbook.md` gets an entry for a record set aside because it kept
  changing, for a comparison refused, and for an incomplete list.

## Impact

- `fcon-sdk`: checks on a flow; the host fetches for one slice of a table; the in-memory engine and
  `MemorySource` check deletes the same way. No new public name.
- `fcon-server`: `data` (reading, sealing), `events` (claims, inbox), `worker` (plans, reads, seals,
  event seals), `engine` (the open seal task of a slice), `registry` (one switch-on check) and `catalog` (recording
  refuses the same), the upgrade's grants.
- One migration that only adds columns and a sequence, and replaces two unique indexes by wider ones.
- Size: about 5,000 lines, two thirds of them tests.
