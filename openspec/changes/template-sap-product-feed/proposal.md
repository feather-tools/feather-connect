## Why

The owner wants to run Feather Connect end to end as soon as possible: copy a ready-made flow,
run it against the simulated SAP system, see the rows land in Postgres, then deploy it on a second
machine and collect findings to set priorities (#125, owner's scope of 23-Dec-2026). Today a
developer can only start an empty flow (`fcon new flow`); a complete flow over the built-in SAP S4
CPI and Postgres connector packages exists only inside the acceptance suite. This change gives
customers templates to start from, and the first one, the SAP product feed.

What people get. A developer types `fcon new --template sap-product-feed` in an empty folder and
gets a project of their own: its flows, settings for the simulated ERP 1 and a local Postgres,
simulated data for its tests, and a README that walks through the trial. `fcon check` and
`fcon test` pass at once, and `fcon run` moves ERP 1's products and prices into two Postgres
tables. The copy is the developer's package, named after its folder; a later version of the
template never changes it. CI copies every template into a fresh folder and checks it, so a
template can't silently stop working.

## What Changes

- **The template mechanism** (R1.7's base, R13.18): `fcon new --template <name>` copies a template
  package's project into the folder, as a package named after the folder (or `--package`). It
  refuses a folder that already holds a project, and an unknown template, naming the ones there
  are. Templates are found through the entry point `fcon.templates` of each installed template
  package, so a template ships and versions on its own (R13.11, R13.18). The copy keeps no link
  to the template package.
- **The CI job**: copies every template in `packages/templates/` into a fresh folder and runs
  `fcon check` and `fcon test` there.
- **The package `fcon-template-sap-product-feed`** in `packages/templates/`, with its own version:
  - the datasets `products` and `prices`, read through the SAP S4 CPI package's streams of the same
    names, each polled by SAP's change time with a look-back, its flow on a schedule of every 15
    minutes, a code default the operator can change and clear (catalog-and-settings);
  - prices split per sales area through a table of slices, one row per sales area (ERP 1's 1000/10
    and 2000/10 in the example); products not split (the hash split waits for #164);
  - the Postgres destination: a route per dataset, writing products and prices into their own
    tables by key. The products route sends each product with the base unit's main barcode; the
    prices route sends only general prices (SAP's condition table 304: no customer, price list or
    other special key), each validity as a row. The hub keeps every barcode and every price, as
    the SAP package reads them (owner, 22-Dec-2026, #124);
  - example settings for ERP 1 and a local Postgres, the SQL that makes the two tables, simulated
    SAP records for its tests, and the README: copy, check, test, run locally, build, publish,
    install, switch, start a worker, watch the dashboard and the tables.
- **Until releases publish the product's libraries**, a developer's copy gets the flow library and
  the connector packages from a package index on their own machine that serves wheels built from
  this repository; `fcon build --bundle` then carries the connector packages to the server
  (design decision 4; owner, 23-Dec-2026: PyPI follows in #170).

Not in this change (#169): the Zakya route, approval gates, the nightly comparison and deletes,
products split by hash, pushes, the trial against a CPI test tenant. #59 keeps the five generic
templates of R1.7.

How we will know it is broken: the CI job fails when a template no longer passes its check or its
tests on a fresh copy. At run time the template's flows are ordinary flows: their runs, failed
reads and failed deliveries show on the dashboard and in the logs as every flow's do. Nothing new
to measure or alert on.

## Capabilities

### New Capabilities

- `sap-product-feed-template`: the SAP product feed, copied into a developer's project, moves
  SAP's products, each with its till barcode, and its general prices per sales area into a
  Postgres database.

### Modified Capabilities

- `project-commands`: a developer starts a project from a template, which passes its check and
  its tests at once and is theirs; an unknown template is named, with the templates there are.

## Impact

- Code: `fcon_cli.project.new` (the `--template` option, finding templates by entry point,
  copying and renaming); a new workspace member `packages/templates/fcon-template-sap-product-feed`;
  the root `pyproject.toml` (the template in development's environment); `.github/workflows/`
  (the template job); a small script that builds the product's wheels and serves them as a local
  package index (design decision 4).
- Data: nothing in the product's database. The template's SQL makes two tables in the customer's
  own destination database, beside the Postgres package's record of changes.
- Tests: `fcon_cli` inner tests at 100%; the template's own tests run in its copy (CI job); the
  acceptance scenarios copy the template and run it against the simulator's ERP 1 and the
  scenario's database.
- Docs: the template's README (the trial guide), `docs/project-commands.md` (`--template`),
  `docs/requirements.md` § 7 (R1.7, R13.11, R13.18, R13.19 as they apply).
- Undoing it: remove the template package; `fcon new` without `--template` is unchanged.

## The owner's answers (23-Dec-2026)

The proposal and specs are approved, with the recommendations: (1) a local package index now,
PyPI in #170; (2) every validity of a general price is its own row, keyed by SAP's price key;
(3) the Postgres destination is two routes, one per table; (4) the README's deploy half is checked
against a server and a worker started from this repository on one machine, and says what differs
on a second machine.
