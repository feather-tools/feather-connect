## Context

A connector package declares its connection's OAuth2 sign-in once (`fcon_sdk.kit.OAuth2`, #88,
ADR 0044); each side stores its own values of the fields it names, `read.client_id`,
`write.client-secret` and so on. The hub's worker reads a side's values in one snapshot
(`connections.sign_in_values.read_side_values`), opens its secrets, and gets the side's token
from the shared token service (`connections.tokens`), one row per side. A sign-in secret is kept
with the fingerprint of the token and base addresses it was saved for (C1), and an edit of a
side's sign-in starts that side's token row afresh (`connections.sign_in_edits`). Issue 218's
agreed design (owner, 27-Dec-2026) lets the write side use the read side's client unless the
operator sets its own.

```mermaid
flowchart LR
  op["Operator<br/>connection page, fcon connections"] -- "set / clear write.client_id,<br/>write.client-secret" --> store[("connection_setting<br/>connection_secret")]
  op -- "replace read client" --> edits["sign_in_edits<br/>starts read and write afresh"]
  worker["Worker: read_side_values<br/>(write side)"] -- "own value, else the read side's<br/>(secret: same addresses only)" --> store
  worker --> tokens["token service<br/>one row per side"]
  page["viewing + sign_in_shown"] -- "source 'read side',<br/>'same client as the read side'" --> store
```

## Goals / Non-Goals

Goals: the fallback in the worker and the self-check, shown on the page and `fcon connections
show`, cleared back from either; the write side started afresh by a new read client; the warning
dropped for such a package.

Non-goals: local runs; connections whose operator chooses how each side signs in; the addresses
falling back; a token shared by both sides.

## Decisions

### 1. The package declares it; the server applies one generic rule

`OAuth2(..., write_uses_read_client=True)`; the catalog keeps the key only when it is true, so
every declaration recorded before keeps its JSON and its token fingerprints. The rule lives in one
server function, used by the worker's snapshot and by the page: for the write side, a client id
or client secret the operator has not set is the read side's. Rejected: every OAuth2 package
falling back (a connector whose sides must stay apart would post with the read client when the
write one is forgotten); the server naming SAP (R13.16).

### 2. The read side's secret only for the read side's addresses

The read side's client secret is used for the write side only when the read secret's stored
address fingerprint equals the write side's addresses in force. Rejected: comparing the two sides'
settings only (a read secret saved under older addresses, before C1, would then go out). The
write side's token fingerprint (A5) is of the parts in force and the versions of the secrets it
used, the read side's included, so a token got with the read side's old secret is never used.

### 3. A read side client edit starts the write side afresh too

An edit of the read side's client id or client secret, for a package that declares the fallback,
also locks the write side's token row and starts it afresh, read side first, then write, the
order every such edit takes. Rejected: only when the write side uses the read side's value now
(more reads for no safety: an extra sign-in costs one token call).

### 4. Clearing a secret is a change of its own

`changing.clear_secret` deletes a secret's row, audited with its reason, and starts its side
afresh; it is offered only for the write side's client secret of a package that declares the
fallback (refused otherwise, as clearing would leave the side with no value at all). The page
shows Clear on that row while it is set; the command line adds `fcon connections clear-secret`.

## Threats

- **An operator of another tenant** reads or uses this tenant's read secret: every read keeps the
  tenant from the request's context (convention 11); the fallback reads the same tenant's rows in
  the same snapshot. Test: the snapshot's tenant-scoped query, as today.
- **A compromised or mistyped write token address** receives the read side's client secret: the
  secret goes out only for the addresses it was saved under (decision 2). Test: a write side at
  another token address fails before any call, the token address not called.
- **The secret leaks through the page, a log, an audit record or the package's code**: the page
  reads no sealed bytes (only whether the row exists and its fingerprint); the worker opens it as
  it opens the write side's own; nothing new is logged or handed to the host. Tests: the page's
  HTML holds no secret; the host's request holds only the access token.
- **A stale token after the read client changed**: decision 3 and the fingerprint (decision 2).
  Test: a new read secret shows the write side not signed in yet.
- **A viewer clears a secret**: `clear_secret` takes the same right as setting one
  (`CHANGE_CONNECTIONS`) and needs a reason. Test: a viewer's clear is refused.

Undoing it: the package's declaration turns it off (a package version without
`write_uses_read_client`); nothing in the database changes shape.
