## Why

A newcomer has no example that runs on live data: the templates read a sample table or the simulated
systems, which change only when someone changes them. And until the first release, no project can be
tried on a hub at all, since `fcon dev` takes the product's packages from a package index that holds
nothing yet (issue #295, agreed by the owner on 01-Jan-2027).

## What Changes

- **A template `currency-rates`**: one flow reads daily currency rates from Frankfurter, a free public
  web API that needs no key, and keeps each in a Postgres table. A new day's rates are added and a
  corrected one is changed, so the hub shows what it does with data that really moves. It uses the
  built-in connectors for JSON web APIs and for Postgres, unchanged.
- **The checkout's own package index works with `fcon dev` and `fcon build`**: `scripts/product_index.py`
  serves the pages a release publishes, with the checksums a build needs. A project uses it while
  `UV_INDEX` names it, with no change to its own files.
- **A template may name a free public data API** it reads (convention 9, R13.17).

Not in this change: other live examples (gold rates, earthquakes), and any change to a connector, the
engine or the database.

How we will know it is broken: the template runs on a developer's machine, in CI and in the acceptance
suite, and the index only on a developer's machine. Nothing to log, measure or alert on.

## Capabilities

### New Capabilities

- `currency-rates-template`: each day's currency rates, and their corrections, reach a database.

### Modified Capabilities

None. The Release 0.1.0 scenario already promises each template; its page object learns the new one.

## Impact

- Code: a new package under `packages/templates/`, with its workspace, Dockerfile, CI (deptry) and
  `scripts/release.py` entries; `scripts/product_index.py`, which takes the index's pages from
  `scripts/release.py`.
- Acceptance suite: `pages/template_project.py` and `steps/templates_steps.py` learn the template;
  `support/rates_api.py` stands in for the API; `pages/release_rehearsal.py` lists the template.
- Requirements: R1.7, R13.11 and R13.17 in `docs/requirements.md` § 7; AGENTS.md, convention 9.
- Docs: `docs/project-commands.md` (Before the first release), the getting started page, `docs/architecture.md`.
