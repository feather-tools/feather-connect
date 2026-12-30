## Why

`fcon data retry`, `skip`, `supersede` and `resend` move a delivery or a set-aside record by writing
straight to the database as `system:fcon-data`, so the audit log can't say who did it, and they
need the product's database address, which developers don't get (the owner, 25-Dec-2026). Build 2
of issue 209 put every one of these moves on the delivery's page, in the API and in
`fcon deliveries …` with a token, each audited under the person's or the token's name. The owner's
decision of 29-Dec-2026 (issue 209, points 1 and 9, and point 12b's correction) removes the
`fcon data` versions once those exist.

What people get: one way to retry, skip, supersede or send a record again, which always records
who did it and why. Nothing is lost: each action is on the dashboard and in `fcon deliveries`.

## What Changes

- **BREAKING** `fcon data retry`, `fcon data skip`, `fcon data supersede` and `fcon data resend` are
  removed. Their replacements are `fcon deliveries retry|skip|supersede|send-again` (an operator's
  token) and the Retry, Skip, Supersede and Send again buttons on the dashboard.
- The acceptance scenarios that drove these commands (the warehouse catching up after it was down,
  a failed delivery skipped, superseded, or refused a version of changes only, a set-aside order
  sent again, a rejected record sent again, and the readiness scenario that retries a failed
  delivery) now drive `fcon deliveries`, checking what they checked before. None is deleted.
- The docs that name these commands name their replacements.

Not in this change: `fcon data deliver` (build 3b, its own change, after this one merges), the
other `fcon data` commands (`deliveries`, `follow`, `xref`, `set-aside`, `waiting`, `replay`,
`reverse`, `dismiss`), and the schema.

How we will know it is broken: nothing new to log, measure or alert on; the moves keep the audit
records build 2 gave them.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `deliveries`: skipping or superseding a delivery always records who did it and why, since the
  only ways left are the dashboard and a token.
