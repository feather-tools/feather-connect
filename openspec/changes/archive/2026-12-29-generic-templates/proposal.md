## Why

A developer new to Feather Connect learns fastest from a working project they can change. The two
templates of issue 243 show an ERP and a till; the common shapes of R1.7 have none yet: copying a
database table into a warehouse, loading a web API into a warehouse, and passing on what a webhook
says changed. Each is a minute's work from `fcon new --template`, on the built-in connectors only,
and runs at once against a local Postgres or the simulated ERP 1 and POS 1 (issue 59, scope agreed
by the owner on 29-Dec-2026).

## What Changes

- **Three templates**, each its own package, released with the product like the two before them:
  - `table-to-warehouse`: a Postgres table read by what changed into a DuckDB file or MotherDuck.
    The copy brings a sample table of three orders to make in a local Postgres.
  - `api-to-warehouse`: a JSON web API's list, a page at a time and by what changed, into a DuckDB
    file or MotherDuck. The copy reads ERP 1's materials.
  - `webhook-to-api`: a dataset told of changes by a signed webhook; the hub fetches each record
    the webhook names from its API and writes it to a second API. The copy takes ERP 1's word that a
    material changed, fetches it from ERP 1 and sets it as an item of POS 1.
- **Each copy is complete**: its code, example settings for a developer's machine, the SQL its
  tables need, tests with simulated records, and a README that is the guide from the first run to
  a server.
- **CI and the release take them in** as they took the first two: each is copied, checked and
  tested in CI, and each is in the release's list of packages.

Not in this change:

- The fan-out demo: `erp-materials-to-pos` already sends to two destinations and
  `pos-sales-posting` to three.
- Files to database: moved to M2 (#253).

How we will know it is broken: the templates run only on a developer's machine, in CI and in the
acceptance suite. Nothing to log, measure or alert on.

## Capabilities

### New Capabilities

- `table-to-warehouse-template`: a database table's rows reach a warehouse.
- `api-to-warehouse-template`: a web API's records reach a warehouse.
- `webhook-to-api-template`: a record a webhook names is fetched and reaches a second API.

### Modified Capabilities

None. The Release 0.1.0 scenario already promises each template; its page object learns the new
ones.

## Impact

- Code: three new packages under `packages/templates/`, with their workspace, CI (deptry, the
  copied-template job reads the folder) and `scripts/release.py` entries; the CLI's template tests
  name them.
- Acceptance suite: `pages/template_project.py` and `steps/templates_steps.py` learn the three
  templates; `pages/release_rehearsal.py` lists them.
- Requirements: R1.7 and R13.11 in `docs/requirements.md` § 7.
- Docs: `docs/architecture.md` (the templates' paragraph), the README's list of templates.
