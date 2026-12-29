## Why

Feather Connect is a general-purpose product, but its simulator, its specs and two of its packages
are shaped on two vendors' systems: an ERP reached through SAP's integration layer, and Zakya's
point of sale. The owner moved those to the private repository fcon-ready-made-integrations
(28-Dec-2026), where they now live (issue 243). What is left here must still let a developer try
the product, and let its own scenarios test it, with nothing from that repository.

What people get. A developer starts the simulator and finds a small ERP and a small till: a
material and its price added by hand in the ERP reach the till and a Postgres table through one
example flow, and a bill rung up in the till is posted back to the ERP, lands in Postgres and shows
in a DuckDB report through another. A price check in Postgres shows any sale made at a price other
than the ERP's. Both flows are templates, so `fcon new --template` gives a working project in a
minute. The product names no vendor anywhere.

## What Changes

- **ERP 1, light and generic.** It holds materials and their prices, served as plain JSON, a page
  at a time and by what changed since a time, behind OAuth2 with client details. It takes the
  sales a POS sends it. One page of its own on the control page, like any other system.
- **POS 1, light and generic.** It takes items and prices, and holds bills and bill lines as two
  kinds of record, each added with the simulator's ordinary add form. It serves them as plain
  JSON, a page at a time and by what changed, behind OAuth2 with a refresh token.
- **Both keep the ids `erp-1` and `pos-1`**, and what the simulator kit gives every system: their
  state across a restart, a reset to a starting set, manual mode first, automatic mode, failure
  scenarios.
- **Two example templates**, on the built-in connectors only, each named for what it sends
  (the owner, 29-Dec-2026):
  - `erp-materials-to-pos`: the ERP's materials and prices, read once, sent to the POS over HTTP
    and into Postgres.
  - `pos-sales-posting`: the POS's bills and their lines, read once, posted to the ERP as sales
    over HTTP, written into Postgres, and written into DuckDB with a report of what sold. A sale of
    more than 10,000 waits for approval before it reaches the ERP; Postgres and DuckDB get it at once.
  - In Postgres, a price check lists the sale lines whose price differs from the ERP's current price.
- **The scenarios move.** Every scenario that used the vendor-shaped ERP 1 or POS 1 to test the
  hub (OAuth2 sign-in, connections, the simulator's control page and faults) uses the light ones.
- **Removed:** the SAP S4 CPI connector, the SAP product feed template, the vendor-shaped parts of
  the simulator, their specs, and the vendor names in the product's code and help text.

Not in this change:

- The SDK and the simulator kit released as libraries for the other repository (#25, #235).
- The feed of #227, to be settled with the owner when #227 is picked up.

How we will know it is broken: the simulator and the templates run only on a developer's machine
and in the acceptance suite, never in production. Nothing to log, measure or alert on.

## Capabilities

### New Capabilities

- `erp-materials-to-pos-template`: the ERP's materials and prices reach the POS and Postgres.
- `pos-sales-posting-template`: the POS's sales reach the ERP, after approval when large, and
  Postgres and DuckDB, with a report of what sold and a check of the prices charged.

### Modified Capabilities

- `simulator`: its examples use the light ERP 1.
- `erp-simulator`: rewritten for the light ERP 1.
- `pos-simulator`: rewritten for the light POS 1.
- `connections`: its examples sign in to the light systems.
- `oauth2-sign-in`: its examples sign in to the light systems.
- `project-commands`: its help names a generic template.

### Removed Capabilities

- `sap-s4-cpi-connector` and `sap-product-feed-template`: moved to fcon-ready-made-integrations.

## Impact

- Code: `simulator/packages/fcon-simulator` (`erp`, `pos` rewritten); two new packages under
  `packages/templates/`; `packages/connectors/fcon-connector-sap-s4-cpi` and
  `packages/templates/fcon-template-sap-product-feed` removed, with their workspace, CI, Dockerfile
  and release entries; one help text in `fcon-cli` and one docstring in `fcon-sdk`.
- Acceptance suite: the ERP and POS pages and steps rewritten; the SAP connector's pages and steps
  removed.
- Requirements: § 1, R9.3, R13.8, R13.11, R13.16 (modified), R13.17, R13.18, R13.19, R13.20,
  R13.21 and the M1 milestone's row. ADR 0063,
  superseding part of ADR 0041 and ADR 0040. `AGENTS.md` convention 9 says *ready-made*.
- Docs: `docs/architecture.md` (the simulator's systems), `simulator/README.md`, the README.
- Undoing it: nothing in a deployed hub changes. The removed code lives on in the ready-made
  repository; a revert of this PR brings it back.
