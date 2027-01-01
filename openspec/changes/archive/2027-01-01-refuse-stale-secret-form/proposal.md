## Why

A secret must go only to the address it was entered for. Changing a side's address already removes
that side's sign-in secrets, so they are entered again (issue 88, B1). One narrow way around that is
left. An operator opens the form for a secret that is not set yet. Someone else then changes that
side's address. The operator saves, and the secret is kept for the new address, which they never
saw. The same happens to a form opened on a secret that is set, when someone else changes the address
and enters the secret again. This change (issue 159) closes both.

What people get: an operator's secret is never kept for an address that changed while they were
entering it. They are told the addresses changed, check them, and enter the secret again.

## What Changes

- **The form remembers the addresses it was opened with**: the base address and the token address
  of the side the secret belongs to.
- **A save is refused when either has changed since.** Nothing is stored. The message says so and
  what to do: "The addresses of shop-erp's write side were changed by someone else since you opened
  this form. Nothing was saved. Check the addresses, then enter the secret again."
- **The page then shows the addresses in force**, as it does for any change made since it was read.

Not in this change:

- The command line (`fcon connections set-secret`): it opens no form and shows no address.
- The form that saves a side's kind of sign-in, address and secrets together: it already refuses a
  save when an operator changed the side's address since it was read.
- Secrets that are not part of a side's sign-in: they are not tied to an address.

How we will know it is broken: each refusal writes a line to the log and a record to the audit log,
as every refused change to a connection does, naming the connection and the secret, never the
secret's value. No new metric or alert.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `oauth2-sign-in`: saving a sign-in secret on the connection's page is refused when the addresses it
  would go to changed since the form was opened.

## Impact

The connection's page and the service that saves a secret. No database change and no new dependency.
