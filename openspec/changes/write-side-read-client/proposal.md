## Why

An SAP S4 CPI connection signs in on each side with a CPI technical user's client details. The
owner decided (22-Dec-2026, on #124) that one client serves both sides by default, its rights
coming from CPI's roles, and that an operator may still give the write side a client of its own.
Today the operator has to type the same client id and secret on both sides, and every test of
the connection warns that writes are not separated from reads. This change (issue 218, the owner's
agreed design of 27-Dec-2026) lets the write side use the read side's client unless the operator
sets its own.

What people get. An operator sets the read side in full and only the write side's two addresses;
the sales are posted with the read side's client. The connection's page shows the write side's
client id in force with its source, "read side", its client secret as the read side's, and "same
client as the read side" on the write side's Sign-in line. An operator who wants a separate write
client sets it, and Clear goes back to the read side's.

## What Changes

- **A package says its write side uses the read side's client** (design point 1a): a new choice
  on the kit's OAuth2 sign-in; the SAP S4 CPI package makes it. Only the client id and the client
  secret fall back (1b); a refresh token never does.
- **The read side's secret goes only where it was entered for** (1c): the write side uses it only
  while its token and base addresses are the read side's; otherwise its client secret is not set.
- **Clear back to the read side's** (1d): the write side's own client id and client secret can be
  cleared, on the page and with `fcon connections clear` and a new `fcon connections clear-secret`.
- **The value in force and its source**: the page and `fcon connections show` give the write
  side's client id as the read side's, source "read side", and its secret as "the read side's".
- **"Same client"** (point 2): the write side's Sign-in line ends with "same client as the read
  side" whenever both client ids in force are the same.
- **Tokens stay one per side** (point 3); a new read side client id or secret starts the write side
  afresh too.
- **No "writes are not separated" warning** for a package whose write side uses the read side's
  client by default (point 4); other packages keep it.

Not in this change: local runs (`fcon run`, `fcon data deliver`), whose local settings keep giving
each side's client; connections whose operator chooses how each side signs in; the base and token
addresses falling back.

How we will know it is broken: a write task fails before any call with "sign-in failed: the client
secret isn't set. Fix the connection's secrets" when the read side's secret can't be used (logged
and audited as any sign-in failure, never a secret); each clear is audited with its reason. No new
metric or alert; `docs/runbook.md` updates the "writes are not separated" entry and the "sign-in
failed" entry.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `sap-s4-cpi-connector`: the write side signs in with the read side's client unless it has its own,
  shown as "same client".
- `connections`: no "writes are not separated" warning when a package's write side uses the read
  side's client by default.
