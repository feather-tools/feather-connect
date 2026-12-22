## Why

The Codex review of PR #142 (the simulators, #131 to #133) found nine smaller faults in the
simulator after its two must-fixes were made there. Issue 144 lists them (rating green, M1.1).
Each one makes the simulator behave less like the systems it stands in for, or makes a test or a
long automatic run go wrong, so a connector tested against it can pass or fail for the wrong
reason. All nine are inside `simulator/`; the product is not touched.

What people get:

- **A hub address that can't be used stops the start**, saying which setting is wrong, instead of
  the simulator starting and then failing on every visit to its control page.
- **A link to an entry leads back to it**, even when its key holds a character such as `#`.
- **The data faults apply to a read of one entry too**, on ERP 1 as they already do on POS 1:
  an entry changed a moment ago is held back while late rows are on, and a field is added or
  removed when those faults are on.
- **Automatic mode keeps going when ERP 1 holds no product**: the round skips the new and changed
  prices and does its other steps, instead of stopping at the prices every round.
- **Saving the failure scenarios leaves a fresh POS access token working**, unless the expiry is
  actually switched on again.

And, with no change a person sees:

- A test may send an entry's number key unchanged when it changes the entry.
- A posted sales order or goods movement is kept with all its items, or not at all, if the
  simulator stops half way.
- A long automatic run no longer remembers every deleted entry for ever: ERP 1 and POS 1, which
  never serve deletions, keep none, and a plug-in system that serves them keeps the newest
  10,000 of each kind (the owner's choice, 22-Dec-2026).
- The command tests stop the simulator on Windows the way the product's server tests do.

Not in this change: anything in the product; new failure scenarios; deletions served by ERP 1 or
POS 1 (neither real system serves them).

## What Changes

- ERP 1: the hub's webhook address is checked fully at start (its port and its host), and still
  never echoed; the links in its OData answers encode the key; a read of one product, price or
  document applies the data faults as a list does; a posting's document and items are kept in one
  step of the state file.
- The kit: a number key sent unchanged in a change is taken; the state remembers deleted entries
  only for a system that serves deletions, the newest 10,000 per kind; a POS failure scenario's
  switch-on is noticed only when it is switched on, not each time the settings are saved;
  automatic mode leaves out the prices when no product is held.
- `SimulatedSystem` gets a flag saying whether the system serves deletions (off by default), and
  `simulator/README.md` tells a plug-in's author when to set it.
- The command tests' shutdown follows `packages/fcon-cli/tests/test_server_command.py`.

How we will know it is broken: the simulator is a test tool and never runs in production. It
already logs one line per call and per failed automatic round; nothing new to measure or alert on.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `simulator`: a read of one entry meets the data faults too (late rows).
- `erp-simulator`: a hub address that can't be used stops the start; a link to an entry leads back
  to it; automatic mode goes on with no product to price.
- `pos-simulator`: saving the failure scenarios leaves a fresh access token working.

## Impact

- Code: `simulator/packages/fcon-simulator/` only (`erp/webhook.py`, `erp/odata.py`,
  `erp/iflows.py`, `erp/postings.py`, `state.py`, `system.py`, `automatic.py`, `pos/tokens.py`,
  `tests/test_command.py`), `simulator/README.md`.
- Acceptance tests: steps for the new scenarios in `acceptance-tests/`.
- No product package, schema, setting, dependency or ADR changes.
