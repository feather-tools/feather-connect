## Why

An operator says what waits for approval on a route's What waits page by typing a rule's name and a line
of words such as `price moves over 30%`, and must know those words. The common choices should be ticked, any
number at once, and the rest made by choosing a column, a condition and a value (issue 198; the owner,
25-Dec-2026 and 26-Dec-2026). Rules are written with symbols, one way everywhere: `price change > 30%`.

## What Changes

- **Tick boxes** on the What waits page: every delete, every new record, every update, and the flow's own
  code. Each shows what waits when it matches, its source and how many of the last 7 days' changes it would
  have held, ticked or not; one Save. A required one is ticked and locked; in "No approval" the others are
  off and greyed.
- **The rule maker:** column, condition, value and what waits, chosen; tried, then saved under a name the
  page makes. The columns are the fields the route sent in the last 7 days.
- **Rules written with symbols:** `price < 1.00`, `price > 9999`, `price change > 30%`, `price change > 5.00`;
  the rest as today. The earlier words are still read, so stored settings and published packages keep
  working, and every page, command and error shows symbols.
- ADR 0058, proposed: approval rules written with symbols.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `approvals`: the operator ticks what waits and makes a rule by choosing; rules are written with symbols.

## How we will know it is broken

Nothing new to watch: a change of a setting is audited as before, and a refused one says why on the page.

## Impact

- Code: `fcon_sdk.core.gate` (the spelling), `fcon_server.waits_views`, `waits_pages` and its template.
- Database: none. No migration; stored rules in words are read as they are.
- Docs: `adr/0058`, `docs/server-commands.md`, `docs/project-commands.md`, `docs/requirements.md` § 7.
