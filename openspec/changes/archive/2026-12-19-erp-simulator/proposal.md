## Why

The SAP product feed (#125) reads products and prices from SAP S/4HANA, an ERP, through SAP Cloud
Integration (CPI), the integration layer a customer puts in front of it. A developer or a test
environment rarely has either, and the real pair has behaviour a connector must get right: a
sign-in, a security token to fetch before a write, a version to send back with it, a list of
allowed APIs, and prices valid from a date. Issue 131 built the simulator app and the kit a
simulated system is written with; issue 132 asks for the simulated SAP system itself, so #125
runs end to end in a test environment with no change to the connector or the flow (R13.21,
R9.3, with the behaviour to copy listed in #124 point 12, and the webhook of #58).

What people get:

- **A simulated SAP S/4HANA, reached through CPI**: a program signs in, then reads products and
  prices through a read iFlow (CPI's name for one integration flow) and changes them through a
  write iFlow, in the shape SAP's standard released APIs answer, so a connector written for the
  real system needs no change.
- **Products and prices to work with**: five products, each with a price in rupees, one of them
  valid from a future date; changed by hand on the control page or at a set interval in automatic
  mode, which makes prices valid from today or up to 30 days ahead.
- **Changes since a time**, paged, as a feed reads them.
- **SAP's own refusals**: a path off the iFlow's allow-list, a write with an out-of-date version,
  the security token's fetch failing or the token expiring, an expired sign-in, the call limit,
  and the failure scenarios every simulated system has (slow, failed and dropped calls, and the
  data faults of R13.4).
- **Price changes pushed to the hub** as a webhook, each push shown in an "Events sent" table
  with the hub's answer.
- **Each call shown with its source**: the call log shows the source header (X-Fcon-Source) the
  hub sends, beside the answer given.

Not in this change: the end-to-end run of #125 against it (#125's code is not built yet; this
change gives it what it needs, and #125's own change runs it); a signature on the webhook (until
#58 says which); SAP's XML answers and the APIs' `$metadata` documents (A2 in the design).

## What Changes

- A new module of the simulator's one package (R13.21), `fcon_simulator.erp`, listed as the
  simulated system `erp-1` ("ERP 1", imitating SAP S/4HANA behind CPI): its products and prices, its
  starting set, its sign-in, its read and write iFlows, its own failure scenarios and its webhook.
- Three additions to the kit in `fcon-simulator`, which any simulated system can use and which
  change nothing for a system that does not:
  1. a request header a system names is kept with each call and shown as a column of the call log;
  2. a system can record the events it sent ("Events sent", on the page and in the control API);
  3. a system can send a request in the background from a change listener, and record its result.
- Its sign-ins, and the kit's revisions, events and call headers, are kept in the simulator's state
  file (#131), so they are there after a restart.
- No product package, schema, setting or behaviour changes.

How we will know it is broken: the simulator is a test tool and never runs in production. While
it runs it logs one line per call it answered and one per event it pushed, with the answer, and
keeps both on its page. Nothing to alert on.

## Capabilities

### New Capabilities

- `erp-simulator`: the simulated ERP system as a connector, a tester or a test meets it:
  signing in, reading products and prices, changes since a time, writing a price safely, the
  allow-list, price changes pushed to the hub, each call's source, and its section of the
  control page.

### Modified Capabilities

None. The kit's additions are seen only through a system that uses them, so they are promised
in this capability, for ERP 1.

## Impact

- New: `simulator/packages/fcon-simulator/src/fcon_simulator/erp/` (the module, its starting
  set) and its tests in `simulator/packages/fcon-simulator/tests/erp/`.
- Touched outside the new module, minimally:
  - `simulator/packages/fcon-simulator/`: the kit's three additions (the call log's headers,
    events sent, sending in the background), the page's and the control API's show of them, and
    their tests; the state file's schema (version 2: revisions, events, call headers); one entry
    point line in its `pyproject.toml`;
  - `simulator/pyproject.toml` (pytest's path to the SAP tests' helpers); no new dependency: the
    webhook is sent with Python's own HTTP client;
  - `simulator/compose.yaml` (the webhook's setting, passed through) and `simulator/README.md`;
  - `acceptance-tests/` (this capability's steps and page objects: a program calling ERP 1,
    a receiver standing in for the hub; the simulator helper passes the webhook setting);
  - `docs/requirements.md` § 7 (R9.3, R13.21) and `docs/architecture.md` (one line in the
    simulator's section).
- No migration, no change to the product's dependencies, no new ADR (ADR 0040 covers it).
