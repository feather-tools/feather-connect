## Context

Issue 59, scope agreed by the owner on 29-Dec-2026: three of R1.7's templates, each its own package
`fcon-template-<name>` like issue 243's two, runnable on copy, built only on the built-in connectors
(HTTP, Postgres, DuckDB). Nothing here touches the engine or needs #207.

```mermaid
flowchart LR
    subgraph table-to-warehouse
      PG[(Postgres table orders)] -->|table stream, by updated_at| T1[flow orders-to-warehouse] -->|upsert| D1[(DuckDB orders)]
    end
    subgraph api-to-warehouse
      ERP1[ERP 1 /api/materials] -->|HTTP stream, pages, changed since| T2[flow materials-to-warehouse] -->|upsert| D2[(DuckDB materials)]
    end
    subgraph webhook-to-api
      W[signed webhook names TEA-001] --> HUB[hub /hooks/...] -->|fetch one=/api/materials/key| ERP2[ERP 1] --> T3[flow materials-to-pos] -->|PUT /api/items/key| POS1[POS 1]
    end
```

## Goals / Non-Goals

**Goals:** three copies that pass their tests and `fcon check` at once, and run against a local
Postgres or the simulator by their README's steps.

**Non-Goals:** the fan-out demo (covered by issue 243's two), files to database (#253), any change
to a connector, the simulator or the engine.

## Decisions

1. **Names follow R1.7's words**: `table-to-warehouse`, `api-to-warehouse`, `webhook-to-api`, as the
   issue names them. These templates teach a shape, not a business process, so the shape is what
   the name says. Rejected: names of what is sent (`orders-to-warehouse`, ...), as issue 243's
   two have; there the business process was the point.
2. **The table template brings its own sample table** (`sql/sample.sql`: three orders in a table
   `orders` of the developer's local Postgres). Rejected: reading the shop's `materials` table
   that `erp-materials-to-pos` writes, which would make one template need another before it runs.
3. **The webhook template's example is ERP 1's materials set at POS 1 as items**: ERP 1 already
   serves one material at `/api/materials/{material}` and POS 1 takes `PUT /api/items/{material}`,
   so the mapping is three fields. The light ERP 1 sends no webhooks, so the README shows how to
   sign and send one by hand, as the system would. Rejected: POS 1's bills posted to ERP 1 as
   sales, which repeats `pos-sales-posting`'s route and needs its line mapping.
4. **The webhook scenario runs on the hub**: only the server takes a webhook, so the project is
   recorded, its connections and webhook secret set, and a worker runs it, as its README's second
   part says. The warehouse scenarios run locally with `fcon run`, as the first two templates' first
   scenarios do.

## Risks / Trade-offs

- A local `fcon run` of `webhook-to-api` has no webhook: it reads ERP 1's list once, as if every
  material had been named. The README says so; the hub fetches only what a webhook names.
- Undo: three new packages and their list entries; removing them changes nothing else.
