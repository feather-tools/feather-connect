# ADR Review Manifest

- Status: completed
- Review date: 2026-12-18

## Review Summary

No decision of this change outlives it. POS 1, the simulated Zakya POS, is one module of
`fcon-simulator` in the shape ADR 0040 set (found by an entry point in that package's `pyproject.toml`, written with
the kit, its state kept in the simulator's state file). Its call shapes, token handling, scenarios
and paging (`design.md`) follow Zakya's API and are this module's own design, changed with it if
#123 or #88 say otherwise. It adds no dependency beyond what
`fcon-simulator` already brings (FastAPI, Starlette); the tokens come from Python's `secrets`.

## In-Force ADRs Reviewed

- 0001 to 0040. Relevant: 0040 (the simulator apart from the product, one package, each
  simulated system a module, its state in a SQLite file), 0006 (settings from environment
  variables: this module adds none), 0008 (`fcon` technical names: `fcon_simulator.pos`).

## New Durable ADRs Created

None.
