# ADR Review Manifest

- Status: completed
- Review date: 2026-12-22

## Review Summary

No new durable decision. The nine fixes stay inside the simulator as ADR 0040 lays it out (a uv
project of its own, one package, each system a module, its state in a SQLite file). The kit's
two additions, a `serves_deletions` flag on a simulated system and a public `changes()`
transaction on its state, extend the kit within that decision. No new dependency, schema or
pattern.

## In-Force ADRs Reviewed

- 0001 to 0046. Relevant:
  - 0040 (the simulator apart from the product, one package, each system a module, its state in
    a SQLite file): followed.
