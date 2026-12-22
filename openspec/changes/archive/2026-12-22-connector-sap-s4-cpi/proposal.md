## Why

The first flow reads SAP S/4HANA's products and selling prices and sends them to several
destinations (#125). It needs a connector that reaches SAP the way the owner's design paper
settled (15-Dec-2026): through one pass-through integration flow (iFlow) in the customer's SAP
Integration Suite (CPI), which forwards ordinary calls to SAP's standard released APIs and refuses
anything off its allow-list, with all knowledge of SAP's data kept on Feather Connect's side.
This change (issue 124, reads only) builds that connector, the iFlow it needs, and the simulated
ERP it is tested against.

What people get. A developer binds the streams "products" and "prices" and gets one record per
product, with its name, barcodes, sales areas and tax classification, and one record per selling
price, keyed by product, sales area, condition type and start date. Reads find what changed
since the last read by SAP's change time, with a look-back; every record can be listed for a
full comparison, and a price SAP pushes is read at once. An operator gives the connection the
iFlow's address and the client details of one CPI technical user, and tests it: the test checks
that the iFlow is the version the package needs and lets through what it reads, changing
nothing. The package ships the iFlow's source and builds the one archive the customer imports
into CPI, its allow-lists written from one file in the package.

## What Changes

- **The package** `fcon-connector-sap-s4-cpi`, in `packages/connectors/fcon-connector-sap-s4-cpi/`,
  shown as "Connector for SAP S/4HANA through SAP Integration Suite (CPI)", registered through the
  `fcon.connectors` entry point (ADR 0041). It depends on the connector kit only: calls go through
  the kit's shared web client.
- **The connection**: the iFlow's runtime address, the token address, the client id and the
  sealed client secret, set apart for the read side and the write side (R13.20); each side signs
  in with #88's `sign_in=OAuth2(grant="client_credentials", ...)`, one token per side. Two read
  settings: the language of product names (`EN` unless set) and the condition type of selling
  prices (`PPR0` unless set). Reads go only to the iFlow's read entry point; the connector, not the
  flow, picks it, and refuses any call off its own allow-list before sending it.
- **The stream "products"** (agreed point 2): `A_Product` with its description in the connection's
  language, its barcodes with their units, its sales areas (sales organisation and distribution channel, with SAP's
  sales status and deletion flag) and its tax classifications, read with `$expand` and paged by
  key; one record per product, keyed by the product number.
- **The stream "prices"** (point 3): the selling-price condition records of the connection's
  condition type, one record per product, sales organisation, distribution channel, condition type
  and valid-from date, with the amount, currency and valid-to date, and the quantity the amount is for. Special prices, such as one customer's, are
  read too, each saying what it is special for in its record and its key (owner, 22-Dec-2026).
  Every record is kept; the
  connector does not pick the price in force.
- **Finding changes** (point 4): each stream reads by SAP's change time with a look-back (a
  cursor), lists every record (for a scheduled full comparison), and reads records by key (for a
  pushed price). A price push from SAP is taken by #58's webhook receiver and read through the
  connector.
- **Slices** (point 6): the stream "prices" can read one sales area alone and each price carries
  its sales organisation and distribution channel, so a flow splits prices by sales area through a
  table of slices (one row per store, each reading its sales area), as the hub plans today.
  Products are read as one slice until #164.
- **Reads only**: every call goes through the read entry point and is a read on the package's
  allow-list; the scenarios check it in ERP 1's call log.
- **The iFlow** (owner, 22-Dec-2026): one iFlow source, kept unzipped in the package, with two
  entry points, `/http/fcon/read` (CPI role `fcon.read`) and `/http/fcon/write` (role
  `fcon.write`, an empty allow-list until #154). A script builds the one archive, writing each
  entry point's allow-list from one versioned file in the package. Both entry points answer
  `_info` with the iFlow's version and allow-list. The owner checks once in the CPI sandbox that
  the archive imports and runs, and that the read user is refused at `/write`.
- **The self-check** (R13.1): the read side signs in, reads `_info` and checks the version and the
  allow-list against what the package reads, then reads SAP's description (`$metadata`) of each
  API it uses. A refusal says whether CPI or SAP refused, with SAP's own message.
- **The simulated ERP 1 grows** to what the connector reads, staying SAP's shape: products gain
  their descriptions, barcode, sales areas and tax as SAP's related entities (`$expand`), prices
  gain their sales area, reads take a key filter and an order (for paging by key), each iFlow
  answers `_info`, each answer says whether the integration layer or the ERP gave it, two failure
  scenarios join ERP 1's ("the old iFlow", answering version 0.9.0; "the ERP refusing the
  products", SAP's own authorization refusal), and a price push becomes an event the hub's
  receiver takes, signed with the webhook secret.

The owner's answers to the questions the agreed design left open (22-Dec-2026, on #124):

1. **Polling, the nightly comparison and pushes on one dataset.** The hub finds a dataset's
   changes one way: a cursor poll, a full read, or pushed events with a scheduled comparison.
   Point 4 asks for a cursor poll every 15 minutes and a nightly comparison on the same dataset,
   and pushes too for prices. The hub also splits a polled dataset only through a table of slices,
   so products can't yet be split by a hash of their number (point 6; hash buckets are planned for
   pushed datasets only). The owner chose: this change builds the connector's side of all three (read by
   change time, list everything, read by key) and proves each with the kind of dataset the hub
   runs today; letting one dataset be polled, compared nightly and pushed, and splitting a polled
   dataset by hash, is the hub's side, issue #164 (M1), which #125 waits for. The
   15-minute and nightly schedules are the flow's, set in #125's template.
2. **One client by default.** In this change the write side makes no call, so it never signs in.
   The owner chose: the write side's client id and secret falling back to the read side's, the "same
   client" line on the connection's page, and what the self-check says of a shared client, come
   with #154, the first change whose write side signs in. Here the write side is declared, and the
   test says "write side not configured" until it is set.
3. **Sellable.** Each sales area carries SAP's own sales status and deletion flag as they
   are (the owner's choice), and the connector derives no "sellable" flag, because what a sales status means is set up
   per SAP system; #125's routes decide which products a store sells.

Not in this change: writes through the write entry point (#154); SAP's price pushes from S/4HANA
(#155); plants, storage and valuation data (later versions, R13.19); the price in force on a day
(#125); extraction views with change tracking; one dataset polled, compared and pushed, and
products split by hash (#164); the flows' schedules (#125).

How we will know it is broken: a read that fails names the connection, the stream and who refused
it (the integration layer or SAP, with SAP's message), never a token, a secret or a record's
values, through the task's own failure and log line; each read logs its correlation id, which the
iFlow keeps with the CPI message, so a failure can be found in CPI's monitor. The self-check's
lines say the same. No new metric or alert; `docs/runbook.md` gets entries for a refused allow-list,
an iFlow older than the package needs, and a refused sign-in at CPI.

## Capabilities

### New Capabilities

- `sap-s4-cpi-connector`: a developer reads SAP S/4HANA's products and selling prices through the
  built-in SAP S4 CPI package; an operator connects it to the customer's iFlow and tests it; the
  package builds the iFlow archive the customer imports.

### Modified Capabilities

- `erp-simulator`: ERP 1's products come with their descriptions, barcode, sales areas and tax;
  its prices name their sales area; reads page by key; each iFlow says its version and allow-list;
  each answer says who gave it; two new failure scenarios; a price push is a signed event the
  hub's receiver takes, still marked as coming from ERP 1.

## Impact

- Code: a new workspace member, `packages/connectors/fcon-connector-sap-s4-cpi` (the package
  object, the connection's settings, the OData client and paging, the two sources, the
  self-check, the iFlow source and its build script, the allow-list file); the ERP 1 module of
  `simulator/` (its products, prices, query options, `_info` and webhook push).
- Data: nothing in the product's database.
- Tests: the package's inner tests against the ERP 1 module served in process; the root
  `pyproject.toml` runs and measures them. The acceptance scenarios use the simulator's ERP 1, as
  #88's do.
- Docs: the package's README (what it supports, its limits, support level, the CPI setup with the
  technical user's role, the trademark notice, R13.14 and R13.17); `docs/architecture.md` (SAP
  through CPI as an outside system); `docs/runbook.md`; `docs/requirements.md` § 7 (R13.8, R13.20,
  R9.3, R13.21). ADR 0047 (the issue claimed 0040, since taken by the simulator).
- Size: one PR, over the usual 600 lines (a connector, its iFlow and the simulator's growth).
- Undoing it: the product's database is unchanged; a flow that stops using the package leaves
  nothing behind, and the customer removes the iFlow from CPI.
