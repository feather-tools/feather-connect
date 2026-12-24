## Why

An operator can't see what a route is about to send, and can only hold everything or nothing. So a
wrong flag at the source can empty a store's range, a price can go out at half its value, and the
only protection is to approve every delivery by hand, which holds up good changes until someone is
there. This change builds the gate of issue #171: normal changes go at once, unusual ones wait, and
an approver sees what would change before deciding.

What people get: a route that holds nothing but a mass delete until someone asks for more; rules,
set by the flow's designer or the operator, for the changes that need a person, such as a price
that moves more than 30%; the rest of the same delivery still sent; each waiting change shown with
what the destination has now, what would be sent and why it waits; and an approval that sends
exactly what was shown.

## What Changes

- **A gate on each route**, after its transforms and before anything is sent.
- **Modes**, set by the flow and changed per environment by the operator: exceptions only (the new
  default), every record, every delivery, by group, no approval, and watch only.
- **BREAKING:** a route that says nothing about approval now holds a mass delete. Before, it held
  nothing. A route whose approval is already set to `never` still holds nothing.
- **BREAKING:** `per-record` holds each record on its own. Before, it held the whole delivery.
- **Every delivery** is held when it is first tried, with its changes ready to be seen. Before, it was
  held as soon as it was read, with nothing to see.
- **The mass-delete limits**: a number, a share or both, and a smallest number that never waits.
  Only the deletes wait; new and changed records go on.
- **Rules**: a number that moves too far, a value out of bounds, a change to a named field, any
  delete, new record or update, and a precondition written in the flow's code. A rule the designer marks
  required can be made stricter, never looser or off.
- **What a change is compared with**: the destination's value now, where its connector can read it
  (a new, optional part of a connector; the Postgres connector gets it), else the last value sent.
- A destination that skips deletes no longer gets them from a worker (#146), and a slice left with no
  records is cleared on a route that replaces slices (#149 point 1).
- **Deciding**: `fcon holds show`, and approving or rejecting a whole hold or some of its records.
  A reason is needed to reject, and to approve deletes or in a protected environment.
- **An approval sends what was kept**, never the transforms' result run again, in the original order. If
  the destination's value has changed since the approver saw it, the change waits again instead.
- `fcon test` and `fcon run` apply the same gate, so a designer can test a precondition.
- `docs/requirements.md` § 7: R6.7, R6.14, R8.3 and R9.2 updated (convention 18).

## Capabilities

### New Capabilities

- `approvals`: which changes of a route wait for a person, what the approver sees, and what an
  approval or a rejection does.

### Modified Capabilities

- `deliveries`: its requirement on approval moves to `approvals`.
- `server-commands`: an approver sees a hold's changes and decides all or some of them.

## How we will know it is broken

- **Logs** (`fcon.approvals`, with the tenant and the delivery, never a record's key or value): each
  delivery judged, with its changes sent and held by rule; each decision, with how many records;
  each delivery failed because it could not be judged.
- **Measures:** each delivery keeps how many of its changes each rule matched, in watch only too.
- **Alerts:** none is sent yet. `fcon holds` marks a hold that has waited longer than the route's
  limit (a day by default), and #127 turns that into an email. `docs/runbook.md` gets an entry for a
  hold waiting too long and for a delivery that cannot be judged.

## Impact

- Code: `fcon_sdk` (a route's approval, its precondition, a connector's optional reading of current
  values, the rules in the shared core, the in-memory engine, the package host), `fcon_server`
  (delivery, worker, catalog and settings, the holds API), `fcon_cli` (`fcon holds`, `fcon settings
  show`), `fcon-connector-postgres` (current values).
- Database: one migration that only adds: the kept changes, why each waits, and each delivery's
  counts by rule.
- Docs: `docs/requirements.md`, `docs/architecture.md`, `docs/runbook.md`, `docs/server-commands.md`.
- **Not in this change:** the dashboard's pages, choosing what waits on a page with a preview of the
  last 7 days, and seeing what was already sent (the next changes of #171); alert emails (#127);
  deletes held as a dataset is read (`delete_cap`, #164).
