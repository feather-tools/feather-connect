## Why

The hub delivers items and prices to Zakya POS, a point-of-sale app, and reads back the invoices
it makes (#125, #123 point 7). Zakya signs programs in with OAuth2 refresh tokens (#88), limits
calls per minute and per day, and refuses a record it finds invalid while keeping the others. A
developer or a test environment rarely has a Zakya account to try all of that against, and can't
make a real one misbehave on purpose (R9.3, R13.4).

Issue 133 asks for a simulated Zakya POS in the simulator app of #131 (R13.21): a module of the simulator's
one package that a connector reaches at its address exactly as it reaches the real Zakya, and that
a person or a test steers from the simulator's control page and control API. The ERP simulator
(#132, ERP 1) is built beside it; the items and prices POS 1 is sent sit next to ERP 1's
entries on the control page, so a person compares what the hub read with what it
delivered.

What people get:

- **Sign-in as Zakya does it**: a program trades its refresh token for an access token that lasts
  an hour, and every call carries it. A test can make the access tokens expire now, or have the
  refresh token refused, and see the hub refresh or stop.
- **The invoices Zakya serves**: five to start with, read changed since a time and page by page;
  added and changed by a person, a test or automatic mode.
- **The items and prices it was sent**, shown on the control page and to a test, each item as it
  arrived and each price change.
- **Zakya's own refusals**: a record refused for a validation error while the rest of the delivery
  is kept, the per-minute and the daily call limits, an unknown organization, and every common
  failure scenario of #131 answered in Zakya's error format.

Not in this change:

- The end-to-end check that #125 delivers to it in a test environment: #125's connector is not
  built yet. It is listed under "Deliberately not handled" in the PR and runs when #125 lands.
- Price lists (Zakya's price books): a price is an item's rate, changed on the item.
- The authorization-code grant (a person approving the hub in Zakya's own page): only the refresh
  token is simulated, as the hub uses it once connected.
- Webhooks from Zakya to the hub.

## What Changes

- A new module of the simulator's one package (R13.21), `fcon_simulator.pos`, listed as
  the simulated system `pos-1` ("POS 1", imitating Zakya POS): its own calls (sign-in, items,
  invoices), its starting set, its own failure scenarios and its answers in Zakya's error format.
- Its access tokens are kept in the simulator's state file (#131), so they last across a restart
  as they last across a reset.
- The acceptance suite gets POS 1's scenarios' steps and page objects.
- No change to `fcon-simulator` (the app and its kit) or to any product package.

How we will know it is broken: the simulator is a test tool and has nothing to watch in
production, where it never runs. Each call POS 1 answers is one line in the simulator's log and a
row in its calls table, as for every simulated system; no access or refresh token is ever logged.

## Capabilities

### New Capabilities

- `pos-simulator`: POS 1, the simulated Zakya POS, as a connector and a tester meet it: signing
  in with a refresh token and an access token that expires (or is made to expire now), a refused
  refresh token, the invoices read changed since a time and page by page (deletions not served, as Zakya
  serves none), each price change kept beside its item among what it was sent, on the control
  page too, a refused record, the daily limit, and failures told in Zakya's words. Its section on
  the control page and the per-minute limit are the simulator's common promises.

### Modified Capabilities

None.

## Impact

- New: `simulator/packages/fcon-simulator/src/fcon_simulator/pos/` (its routes and starting
  set) and its tests in `simulator/packages/fcon-simulator/tests/pos/`.
- Touched outside the new module, minimally:
  - `simulator/packages/fcon-simulator/pyproject.toml`: its entry point line; `simulator/pyproject.toml`: pytest's path to its tests' helpers.
  - `acceptance-tests/`: `steps/pos_steps.py` and page objects for a program calling POS 1
    (`pages/pos_program.py`), a test driving it through the control API
    (`pages/pos_control_api.py`) and POS 1's section of the control page
    (`pages/pos_control_page.py`).
  - `simulator/README.md`: POS 1 in the list of simulated systems, with its address and scenarios.
  - `docs/requirements.md` § 7: R9.3 and R13.21 name #133 as done.
- The kit and the sample system are unchanged.
- No migration, no change to the product's dependencies, no new ADR (ADR 0040 covers each system as a module).
