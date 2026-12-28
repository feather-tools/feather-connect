## Why

Today a dataset finds its changes one way only: a poll, a full read, or pushes with the flow's schedule as
their full comparison. A source such as an ERP often wants all three on the same data: a poll every few
minutes, webhooks for what can't wait, and a nightly full comparison for what both missed. Making a dataset
per trigger would keep several copies of a record, none known to be the newest. Issue 164 agreed one dataset
with its triggers added to it; issue 207, the last of its four parts, builds it. A polled dataset split by a
key's hash, a field's value, a day or a month can then be read too, once, with each record sorted into its
slice.

## What Changes

- **Two optional lines on a polled dataset.** `change=Cursor(...)` stays the main way, polled on the flow's
  schedule. `pushes=Events(...)` adds webhooks, which are only a notice to fetch the record. `compare=Compare(
  schedule=...)` adds a full comparison on its own schedule. A pushed dataset of today (`change=Events` and the
  flow's schedule as its comparison) works unchanged.
- **One path after every trigger.** A change found by the poll, a webhook, the comparison or a sync by id
  becomes the same record version, with no double versions. The newest still wins (convention 20).
- **`fcon check` refuses a trigger the source can't serve:** webhooks need a source that fetches by id; a
  comparison needs one that lists every record and fetches by id.
- **The comparison's schedule is a dataset setting.** The code gives the default; an operator overrides it,
  clears it back to the code's value, or switches it off. Polls go on while a comparison runs.
- **Read once.** A polled dataset split by its key's hash, a field's value, a day or a month is read once,
  and each record goes to its slice. A pushed dataset's comparison lists every record once, not once per
  bucket. A dataset read from a table of slices keeps one read per row.
- **A record that moves to another slice** is sent from its new slice only once its old slice's earlier
  deliveries have ended, so an older version can't land last.
- **Sync by id on a polled dataset** with webhooks or a comparison, whose source fetches by id.
- **The dataset's page** shows its triggers and both schedules.
- ADR 0061: one read sorted into slices, and a moved record's delivery waits for its old slice.

## Capabilities

### New Capabilities

- `several-triggers`: one dataset polled, pushed and compared in full at once, read once and sorted into
  slices.

### Modified Capabilities

- `record-sync`: a sync by id also works on a polled dataset that takes webhooks or a full comparison.

## How we will know it is broken

- **Logs:** the scheduler's line for each comparison start says it is a comparison; a read's line counts the
  slices it sorted into. Never a key or a record.
- **Seen by the operator:** a comparison run is listed among the flow's runs, marked as a comparison; a
  delivery that waits for a moved record's old slice says which delivery it waits behind. The runbook gets an
  entry, "A delivery waits behind another slice".
- **Alerts:** none new; a failing comparison fails its run, as any run does.

## Impact

- Code: `fcon_sdk` (the declarations, the catalog item, `fcon check`'s rules), the server's plan, read and
  seal tasks, the inbox, the scheduler, the delivery order, the dataset's page and its settings.
- Database: one migration that only adds a column to runs, and replaces two unique indexes with wider ones.
- Docs: `adr/0061`, `docs/architecture.md`, `docs/runbook.md`, `docs/requirements.md` § 7 (R3.3, R3.4,
  R3.21, R3.35, R5.14).
- Not in this change: the SAP feed's move and a full comparison started by hand (#227); triggers on a
  dataset read from a table of slices.
