# ADR Review Manifest

- Status: completed
- Review date: 2026-12-17

## Review Summary

One decision of this change is durable and outlives it: where the simulator lives and how a
simulated system plugs in, which #132 and #133 build on. The rest of `design.md` (one process,
state in memory, the failure scenarios, the control API, no sign-in) is this change's own design.
HTMX for the page's live parts is already ADR 0003's choice.

## In-Force ADRs Reviewed

- 0001 to 0039. Relevant: 0003 (pages rendered on the server with HTMX), 0006 (settings from
  environment variables), 0007 (strict content policy), 0008 (`fcon` technical names), 0015 (one
  image for the product, which the simulator stays out of).

## New Durable ADRs Created

- [0040 The simulator is one package in a uv project apart from the product, its simulated systems modules found by entry point](../../../adr/0040-the-simulator-apart-from-the-product.md) (proposed, for the owner on the PR)
