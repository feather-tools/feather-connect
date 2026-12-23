## Context

`fcon new flow|connector` writes a project from the small files in `fcon_cli/project/skeleton/`
(#52). A template is bigger: a complete flow over built-in connector packages, with its own
version and release (R13.11, R13.18). The first, the SAP product feed (#125, owner's scope of
23-Dec-2026), reads SAP's products and prices through `fcon-connector-sap-s4-cpi` (#124) and writes
them into Postgres through `fcon-connector-postgres` (#121). The acceptance suite's SAP project
(`acceptance-tests/pages/sap_project.py`) already runs such a flow; the template takes its
patterns. The owner will copy the template into a folder of their own, run it against ERP 1, then
publish it to a server on a second machine, so the copy must work outside this repository.

```mermaid
flowchart LR
  dev([Developer]) -->|fcon new --template| cli[fcon command]
  cli -->|finds by entry point fcon.templates| tpl[fcon-template-sap-product-feed]
  cli -->|copies and renames| copy[The developer's project]
  copy -->|fcon run, or a worker after publish| sap[SAP S4 CPI package] --> erp[(ERP 1 / SAP through CPI)]
  copy --> pg[Postgres package] --> db[(The shop's Postgres)]
  idx[Local package index: the product's wheels] -.->|uv lock, fcon build --bundle| copy
```

## Goals / Non-Goals

Goals: the template mechanism; the SAP product feed to Postgres, polled, prices sliced per sales
area; a copy that runs against ERP 1 at once; a README the owner can follow from copy to a worker
on a server; a CI job that copies and checks every template.

Non-goals (#169): Zakya, approval gates, the nightly comparison and deletes, products split by
hash, pushes, the trial against a CPI test tenant. #59's five generic templates.

## Decisions

### 1. Templates are found through the entry point `fcon.templates`

Each template package declares `[project.entry-points."fcon.templates"] <name> = "<module>"`;
`fcon new --template <name>` loads the entry point of that name and copies the folder `project/`
inside that module (read with `importlib.resources`). The template is installed beside `fcon`
(in development, the workspace's environment, through the root's dev group).

Rejected: templates as folders inside `fcon-cli` (they would version and release with the command
line, against R13.18); fetching a template from git or a URL (a network call and a second way to
version packages). The entry point is how connector packages are found (ADR 0041), so a third
party's template works the same way. No ADR: it applies ADR 0041's mechanism and R13.18's
decision.

### 2. The template is a runnable project; a copy renames it

`project/` is a complete project as `fcon new` lays one out (`pyproject.toml`, `fcon.toml`,
`conftest.py`, `.gitignore`, `src/sap_product_feed/`, `tests/`, the README and the SQL), whose
package is `sap-product-feed` and module `sap_product_feed`. A copy writes every file into the
folder, the module folder renamed, the template's module name replaced in every text file and its
package name in `pyproject.toml`, by the new project's (named after the folder, or `--package`;
the README's commands keep the template's name, `--template sap-product-feed`), so its catalog
names are the developer's (`shop-feed.products-feed`). Nothing in the copy names the template
package: a later template version cannot change it (R13.18). The command refuses, writing
nothing, an unknown template (naming those installed), a folder that already holds a project,
and a file that exists.

Rejected: placeholders (`$module`) in the template's files, as the skeleton has. The template
could then not be checked, tested or linted as it is in this repository; a renaming of two
distinctive names is simple and leaves the template a real project.

### 3. Two flows, a Postgres route each; the routes pick, the hub keeps everything

- `products` reads the stream `products`, by SAP's change time with a look-back of 10 minutes;
  its flow `products-feed` sends it to the route `products-to-postgres` (operation `upsert`, table
  `products`, key `product`). The route's transform flattens a product into the table's columns
  (product, name, type, group, base unit, the till barcode) and picks as the till barcode the
  barcode of the base unit that SAP marks main, else the base unit's first, else none.
- `prices` is a table of slices, one row per sales area, each reading the stream `prices` of its
  sales area, keyed by `PriceKey`, by SAP's day count with a look-back; its flow `prices-feed` sends
  it to the route `prices-to-postgres` (`upsert`, table `prices`, key `price_key`). The route's
  transform leaves out a price special to anything (SAP's `SpecialFor` not empty: a customer, a
  price list, a blocked price), which leaves the general prices of condition table 304, and sends
  each validity as a row: product, sales organisation, channel, valid from, valid to, amount, per
  quantity and unit, currency.
- Both flows: `schedule="every 15m"`, a default the operator changes and clears in the catalog's
  settings. Deletes: none reach these routes (a cursor read sees none; deletes are #169's).

Rejected: transforming in the datasets (the hub would keep only the picked barcode and price,
against the owner's decision on #124); one price per product and sales area, the one valid today
(it depends on the day the route runs, goes stale when a validity starts without a change in SAP,
and "the price in force" is a rule the owner has not asked for: every validity of the general
price is sent, and the database's reader picks by date). One flow with both datasets is not
possible: a flow has one dataset.

### 4. Until releases publish them, a local package index serves the product's libraries

A copy depends on `fcon-sdk`, `fcon-connector-sap-s4-cpi` and `fcon-connector-postgres`, and its
dev group on `fcon-cli`; none is on a public index. `fcon build` runs `uv lock`, which must find
them, and the server installs a version's libraries from the package file or from its indexes. A
path to this repository's folders does not do: the lock then names them as local projects, which
the package file leaves out, so a worker could not import the connectors. So `scripts/product_index.py`
builds the product's wheels from this repository and serves them as a flat package index on
`127.0.0.1`; the template's `pyproject.toml` names that index for the product's packages only
(`explicit`, so no other index can serve a package of that name); `fcon build --bundle` puts the
connector packages, and every other library, into the package file, so the server needs no index.
Tried on 23-Dec-2026: `uv lock` resolves them from a folder of wheels served on 127.0.0.1, and the
exported lock gives each its http address, which `--bundle` downloads. The copy's dev group holds
the test kit only, not `fcon-cli`: uv applies an index source to direct dependencies only, so
`fcon-cli`'s own `fcon-server` would not resolve, and `fcon test` runs with `fcon`'s Python anyway.

Rejected: publishing the product's packages to PyPI now (a release decision of the owner's, with
names to claim and a release process; this change should not wait for it); path sources (above);
asking the developer to install the connectors into `src/` as the acceptance suite does (the lock
and the server would not know them). The owner agreed (23-Dec-2026): the local index now, PyPI as
its own chore, #170 (M1.1), which drops the template's index lines and the script. The template
keeps the index to those lines alone, so that move changes one file.

### 5. The local run and the README use the repository's `fcon`

`fcon` runs with the workspace's environment, which holds the connector packages and the
template (`uv run --project <checkout> fcon ...`); the README defines it once as a PowerShell
function. `fcon run` runs the real connectors in memory, so ERP 1 is read and the shop's database
written. Rejected: a separate `uv tool install` of the command line (it would need the connector
packages installed into the tool's environment too, by hand).

## Threats

- **A template file escaping the folder.** A template is installed code, trusted like a
  connector package; still, the copy writes only relative paths that stay inside the folder and
  refuses any other, and never writes over a file (inner tests).
- **A secret in the copy's settings, kept in git.** `fcon.toml` holds only addresses and names;
  the client secret and the database password go in `fcon.local.toml`, which `.gitignore` names,
  or the environment; `fcon check` refuses a secret's value in `fcon.toml` (existing check, run by
  the CI job and the acceptance scenario).
- **A package of the product's name served by another index.** The index lines are `explicit`
  and name only the product's packages, so uv takes them from the local index alone, and every
  other library from PyPI; the lock pins every hash.
- **Rows written into the destination.** The Postgres package writes quoted identifiers and
  parameters only (#121); the write side uses its own database user with rights on the two
  tables and the record of changes.
- **ERP 1's token over http.** Only the simulator is reached over plain http, on this machine
  (`FCON_SIGN_IN_ALLOW_HTTP=true` in the example's local settings, as for the acceptance suite); a
  real CPI tenant is https.

## Risks / Trade-offs

- The second machine's part of the README (publish, install, switch, a worker in
  `deploy/compose.yaml`) is checked here against a server and a worker started from this
  repository on one machine, not on a second machine behind Caddy; the README says what differs.
- The local index is a stop-gap with its own steps in the README; it goes when releases publish
  the packages (decision 4).
- Renaming by text replaces the template's module name wherever it appears; it is distinctive
  (`sap_product_feed`), and an inner test checks a copy's code no longer holds it.

Undoing it: remove the template package and the CI job; `fcon new flow|connector` is unchanged,
and no product data changes.
