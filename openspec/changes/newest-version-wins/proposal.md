## Why

The newest version of a record must always win (Q-19). Issue 164 lets one dataset be polled, pushed
to, compared in full and synced by id at once, so two reads of one record will often run side by
side. The hub can't tell which of two reads is newer: whichever is sealed last wins. It stays right
today only by never letting two reads of a slice run together, so a pushed dataset's events wait
until its scheduled comparison ends, up to an hour for a large source, where Q-01 asks for 30 seconds.

This change is the first of the issue's eight pull requests (`design.md`, "The whole issue"). It
gives the hub a safe way to order two reads, and uses it at once: events are delivered while their
own dataset is compared. The later ones build on it.

What people get: an event reaches its destinations within seconds, comparison or not; an older copy
never overwrites a newer one; and a record changed during a comparison is right as soon as it ends.

## What Changes

- **Each read gets tickets**: a number when it asks the source and one when it has the answer, from
  one counter in the database. No clock is compared. The hub keeps the last read's tickets with
  each record.
- **The newest read wins**: a read clearly later than the kept one is taken, a clearly older one is
  left out. When the two overlapped and disagree, the hub asks the source for that record again.
  The same holds for a record one read found gone.
- **Events no longer wait for a comparison**: a slice can be compared and take events at once.
- **Asking again is bounded**: a record that keeps changing while it is asked for waits longer each
  time, then is set aside, saying so.
- **BREAKING for one kind of dataset**: a pushed dataset can be compared on a schedule only when its
  source can also fetch one record by its key. `fcon check` refuses any other, saying what to add.
  A package published before this keeps taking its events; its scheduled comparison fails, saying why.
- **A developer's changes-only read from the command line is refused** when another read of the
  dataset was kept since it began: "read again".
- Two ADRs: 0052 (tickets) and 0053 (reads of one slice side by side, superseding 0024).

Not in this change: polls beside a comparison, webhooks on a polled dataset, checking deletes at the
source, sync by id, force push. Each comes in its own pull request.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `events-and-readiness`: an event is delivered while its own dataset is compared; the newest copy
  of a record wins; a record the hub isn't sure of is asked for again; a scheduled comparison needs a
  source that can fetch one record.
- `stored-data`: a command-line read overtaken by another is refused.

## How we will know it is broken

- **Logs** (with the tenant, task and dataset, never a key or a record): each seal counts the records
  left out as older and those asked for again. A comparison refused for want of `fetch` says so.
- **Measures**: the inbox shows the records waiting to be asked for again, as it does events.
- **Alerts**: none new. `docs/runbook.md` gets an entry for a record set aside because it kept
  changing, and for a comparison refused.

## Impact

- `fcon-sdk`: a check on a flow with a pushed dataset. No new public name.
- `fcon-server`: `data` (reading, sealing), `events` (claims, inbox), `worker` (plans, reads, seals,
  event seals), `engine` (the open seal task of a slice), the upgrade's grants.
- One migration that only adds columns and a sequence, and replaces two unique indexes by wider ones.
- Size: about 3,000 lines, two thirds of them tests.
