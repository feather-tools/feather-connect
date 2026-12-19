# ADR Review Manifest

- Status: completed
- Review date: 2026-12-18

## Review Summary

No new durable decision. ERP 1, the simulated SAP system, is a module of `fcon-simulator` exactly as ADR
0040 lays out (`fcon_simulator.<system>`, found by an entry point in that package's own
`pyproject.toml`, R13.21), its state kept in the simulator's state file as that ADR says,
and the kit's three additions (headers in the call log, events sent, sending in the background)
extend the kit within that decision. The webhook's format is an assumption until #58 settles it
(design A7), not a lasting choice of this change. No new dependency: the webhook is sent with
Python's own HTTP client, so no dependency ADR is needed (`change-modes` § Defaults).

## In-Force ADRs Reviewed

- 0001 to 0040. Relevant:
  - 0040 (the simulator apart from the product, one package, each system a module, its state
    in a SQLite file): followed; the module, its entry point and its kept state are as it says.
  - 0003 (pages rendered on the server, HTMX for parts that refresh): the "Events sent" table is
    one more part refreshed the same way.
  - 0006 (settings from environment variables): the webhook's address is
    `FCON_SIMULATOR_ERP_1_WEBHOOK_URL`.
  - 0007 (strict content policy): the new table and column add no inline script or style.
  - 0008 (`fcon` technical names): the package, module, setting and source header use `fcon`;
    R13.17 lets the package name the system it simulates.

## New Durable ADRs Created

None.
