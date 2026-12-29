# 0063. Ready-made integrations live in their own repository; the product keeps the generic connectors and light simulated systems

- Status: accepted (the owner, 29-Dec-2026)
- Date: 2026-12-29
- Decision-makers: the project owner
- Decided in: issue #243 (`openspec/changes/light-simulator`); supersedes the part of ADR 0041
  that places the first built-in connectors (Zakya, SAP S4 CPI) and their template in this
  repository, and the part of ADR 0040 that makes every simulated system a module of
  `fcon-simulator`

## Context and Problem Statement

ADR 0041 made each connector a distribution of its own, found through the `fcon.connectors` entry
point, and named the first built-in ones: Postgres, Zakya and SAP S4 CPI, with a template on SAP.
ADR 0040 made every simulated system a module of the simulator's one package. Both kept everything
in this repository.

A connector for one vendor's system, its simulated copy of that system and the flows built on it
change with that vendor and its customers, not with the hub. Kept here, they make a general-purpose,
open-source product carry vendor shapes in its specs, scenarios and simulator (§ 1 of the
requirements), and the owner wants them private (28-Dec-2026). The design already allows the split:
a connector depends only on `fcon-sdk`, a simulated system is a plug-in (`fcon_simulator.systems`),
and a package installs like any third-party one (R13.6, ADR 0045). But the product's own scenarios
use the vendor-shaped ERP 1 and POS 1 for generic tests (OAuth2 sign-in, call faults, the control
page), so removing them would leave the product with nothing to show or test itself on.

## Considered Options

- **Split, with light systems.** Vendor connectors, their simulated systems and their templates go
  to the private repository feather-tools/fcon-ready-made-integrations. The product keeps the
  generic connectors (HTTP, Postgres, DuckDB/MotherDuck), and its simulator keeps `erp-1` and
  `pos-1` rewritten as light, generic systems, with example templates on the generic connectors.
- **Split, deleting `erp-1` and `pos-1`.** The product's scenarios fall back on the acceptance
  suite's own fake servers.
- **Keep everything here** and mark the vendor connectors as examples.

## Decision Outcome

Chosen option: "split, with light systems" (the owner, 28 and 29-Dec-2026).

- **Words.** A *built-in* connector is a generic one in this repository, released with the product
  under its version (ADR 0062). A *ready-made* connector is one for a single vendor's system, in
  fcon-ready-made-integrations, installed like any third-party package (R13.6).
- **What leaves.** The SAP S4 CPI connector, the SAP product feed template, and the simulated
  systems shaped on SAP S/4HANA and Zakya, which live there as the plug-ins `sap-s4-cpi-sim` and
  `zakya-1`. No vendor name is left in the product.
- **What stays.** `erp-1` and `pos-1`, under the same ids, become light and generic: ERP 1 serves
  materials and prices as plain JSON, a page at a time and by what changed, behind OAuth2 client
  credentials, and takes the sales the POS made; POS 1 takes items and prices, and serves bills
  and bill lines, behind OAuth2 with a refresh token. The simulator kit is unchanged: state kept in
  its SQLite file, manual mode by default, automatic mode, failure scenarios.
- **Example flows.** Two templates on the built-in connectors only, each named for what it sends:
  `erp-materials-to-pos`, the ERP's materials and prices to the POS and into Postgres; and
  `pos-sales-posting`, the POS's bills read once and sent along three routes, to the ERP as sales
  (a large sale waiting for approval first), into Postgres and into a DuckDB report (the owner,
  29-Dec-2026). They show one source sent to several destinations (R13.19), which the removed
  template showed before.
- **The simulator stays open to plug-ins.** A simulated system may come from another package
  through the `fcon_simulator.systems` entry point, as the ready-made repository's do; the
  product's simulator holds only the generic ones.

### Consequences

- Good, because the product's code, specs and scenarios name no vendor, and its demos and tests
  need nothing from the private repository.
- Good, because a ready-made connector moves at its vendor's pace, and its repository's CI runs
  only its own scenarios.
- Good, because the light systems are a fraction of the code the vendor shapes were, and show how
  to write a simulated system of one's own.
- Bad, because a change that needs both the kit and a ready-made connector becomes a product
  release first, then a second PR in the other repository.
- Bad, because the product no longer tests its kit against a real vendor's quirks (CSRF tokens,
  OData paging); the ready-made repository's weekly run against the latest `fcon-sdk` is where a
  kit change that breaks one shows.

## More Information

Deleting `erp-1` and `pos-1` was rejected: the acceptance suite's fake servers serve one scenario
each, have no control page, no manual mode and no state across a restart, so the product could no
longer be demonstrated on its own (the owner, 29-Dec-2026). Keeping the vendor connectors as
examples was rejected: the owner wants them private (28-Dec-2026), and examples that track a
vendor's API are not examples. The scope, the words *built-in* and *ready-made*, and how an
organisation changes part of a ready-made connector are in issue #243's comments of 28-Dec-2026.
