## Context

A secret's form on the connection's page posts the secret's version the page read, and a save at
another version is refused (convention 13). A sign-in secret also depends on its side's token and
base addresses: changing one removes the side's secrets (#88, B1), and a secret is kept with the
fingerprint of the addresses it was saved for (C1). The version alone misses an address changed
while the form is open when the secret has no row before and after (version 0 both times), or is
removed and entered again (version 1 both times). The save then keeps the secret for the new
addresses.

```mermaid
sequenceDiagram
  actor A as Operator A
  participant P as Connection page
  participant S as Connections service
  actor B as Operator B
  A->>P: opens the secret's form
  P-->>A: form with the addresses' fingerprint
  B->>S: changes the side's token address
  A->>P: saves the secret, with that fingerprint
  P->>S: set the secret, seen addresses = fingerprint
  S->>S: locks the side, compares with the addresses in force
  S-->>P: refused: the addresses changed
  P-->>A: page with the message and the new addresses (409)
```

## Goals / Non-Goals

Goals: a sign-in secret saved from the page is kept only for the addresses its form was opened with.

Non-goals: the command line; the form that saves a side's sign-in whole; secrets of no sign-in; a
secret's version starting again at 1 (#229).

## Decisions

### 1. The form carries the fingerprint of the side's addresses

The fingerprint C1 already uses, of the side's token address and base address. Rejected: the
version of the side's token row, which also goes up each time the hub signs in, so operators would
be refused when no address had changed.

### 2. A save without the fingerprint is refused

A sign-in secret posted from the page without it, as by a page opened before an upgrade, is refused
as if the addresses had changed. Rejected: letting it through, since leaving the value out would
skip the check. The command line names no addresses and is not checked.

### 3. The fingerprint is made from the addresses the page shows

It is computed from the same settings the page read and prints, not by a second query. Rejected:
asking the database again for the addresses in force, as the save does. An address changed between
the two reads would put the old address on the page beside the new one's fingerprint, and the save
would pass.

### 4. The save compares under the side's lock, before the secret's version

Every edit of a side takes its token row's lock first, so no address changes between the comparison
and the write. The addresses are compared before the secret's version, so an operator whose secret
was removed by the address change is told about the addresses. Rejected: comparing in the page's
route, before the lock, which leaves a moment in which the address can change.

The refusal is a kind of "changed since it was read", so it answers 409, closes the form and is
audited and logged as the others are. A form opened again after another refusal, such as no reason,
keeps the fingerprint it was first opened with.

## Threats

- **An operator's secret goes to an address they never saw**, by accident or because another
  operator with the right to change connections moved the address meanwhile: decisions 1 to 4. Tests:
  the acceptance scenario, and inner tests for the base address and for a secret set again.
- **Someone skips the check** by leaving the fingerprint out or making one up: a missing or wrong one
  is refused (decision 2). Test: a post without it is refused and nothing is stored. Someone who
  computes the right one knows the addresses, and needs the right to change connections anyway.
- **The fingerprint gives something away**: it is made only from two addresses the same page shows,
  never from a secret. Test: the page's source holds no secret, as today.
- **The refusal leaks the secret**: its message, log line and audit record name the connection and the
  side or secret, never the value typed. Test: none of them holds it.

Undoing it: go back to the previous version. Nothing in the database changes.
