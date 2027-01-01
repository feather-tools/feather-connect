## Context

Issue #295. Nothing here touches the engine, a connector or the database. The plan, with what each
choice costs, was approved by the owner on 01-Jan-2027.

```mermaid
flowchart LR
    API[Frankfurter /v2/rates] -->|HTTP stream, from a day on| F[flow rates-to-postgres] -->|upsert by rate_id| PG[(Postgres currency_rate)]
    subgraph before the first release
      CO[checkout] -->|scripts/product_index.py| IX[index on 127.0.0.1:8140] -->|UV_INDEX| DEV[fcon dev --bundle] --> HUB[your own hub]
    end
```

## Decisions

1. **The template lives here and names its API.** It is there to show live data, so it must say whose.
   Convention 9 and R13.17 get one exception, for a template that reads a free public data API.
   Rejected: fcon-ready-made-integrations, which needs a second checkout; a generic "rates API", which
   nobody could run.
2. **A rate's key is its two currencies and its day**, added by a function of the flow
   (`USD-INR-2026-12-30`), since none of the API's fields names a rate. Rejected: the pair alone, which
   would keep only today's rate and show no history.
3. **Later reads start 7 days before the newest day seen**: the API says that its rates can shift as
   more data comes in. Rejected: reading everything each time, which asks a free service for more each
   day; no look-back, which would miss every correction.
4. **The local index serves the pages a release publishes.** `write_index` moves from
   `scripts/release.py` to `scripts/product_index.py`, which release.py already takes `build_wheels` from.
   The listing served until now gave no checksums, and a build refuses a library without one.
   Rejected: packages taken by path in each project's `pyproject.toml`, which every project would have
   to undo at the release.
5. **`UV_INDEX` names the index, not the project.** uv takes an index given so in place of the
   project's index of the same name, so a project's files are the same before and after the release.
   An inner test locks a project this way with uv itself.

## Risks / Trade-offs

- The API may change or go away: the tests never call it, so CI won't tell. The guide names it once,
  as a connection's address, and the flow's path once.
- The local index works with `--bundle` only: a hub in Docker can't reach an index on the developer's machine.
- Undo: a new package and its list entries; the index's script is a developer's tool.
