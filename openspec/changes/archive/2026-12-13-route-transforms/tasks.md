## 1. First-time setup — only what this change adds to `acceptance-tests/`

- [x] 1.1 The flow-tests page object learns: orders with a total, a customer and items; a route's record transform (to cents, leave out test orders, split per item with or without deletes, send under a made key, add the customer's name) and table transform (round totals); another dataset given to the run; what a route received per line or key, deletes included. The delivery project and `support/engine_work.py` learn: a route transform that adds the customer's name, a dataset transform that does the same, a customers dataset with versions, a delivery's and a version's lookup pins. The project-commands page object learns: change the dataset transform with or without raising `transform_version`. The texts the steps rely on live in the page objects

## 2. Step definitions — one task per pending step group; each = fails for the right reason → implement → passes → commit

### Shaping per route (in-memory engine)

- [x] 2.1 route-transforms "The CRM gets the order's total in cents": `@route.transform` run by the in-memory engine; other routes unchanged — red → green → commit
- [x] 2.2 route-transforms "The CRM does not get a test order": `Skip` from a route transform — red → green → commit
- [x] 2.3 route-transforms "The ledger gets one line per item": a list of changes, change ids `key#n`, each with its own outcome and destination id — red → green → commit
- [x] 2.4 route-transforms "A removed item's line stays at the ledger": no delete for a piece a record no longer makes (decision 2, owner's answer) — red → green → commit
- [x] 2.5 route-transforms "The CRM deletes by its own customer key": a delete reaches the transform with its last stored content — red → green → commit
- [x] 2.6 route-transforms "Deleting an order deletes all its lines": a mapped delete expanded to every stored piece — red → green → commit
- [x] 2.7 route-transforms "A ledger that keeps history gets no delete": `Skip` on a delete skips every piece — red → green → commit
- [x] 2.8 route-transforms "Splitting a delete fails the delivery": a list for a delete is a programming error — red → green → commit
- [x] 2.9 route-transforms "The warehouse gets every total rounded at once": `@route.transform_table`, upserts only, after record transforms (decision 3) — red → green → commit
- [x] 2.10 route-transforms "The CRM gets the customer's name": `RunContext.lookup`, pinned to the run's start (decision 5) — red → green → commit

### The owner's answers (issue 55, 13-Dec-2026)

- [x] 2.16 route-transforms "An order that became a test order stays at the CRM": `Skip` never deletes a record sent before — red → green → commit
- [x] 2.17 route-transforms "A cancelled order's lines are deleted": `fc.Delete()` deletes every stored piece; `Delete()` for one piece while another is kept fails — red → green → commit
- [x] 2.18 R4.4 moved to issue 56 in `docs/requirements.md` § 7, the proposal and the design

### Pinned lookups (Postgres engine)

- [x] 2.11 route-transforms "A retry still sends the name the first attempt saw": route transforms in the host's deliver frame (decision 1); `fcon.lookup_pin` and the supervisor's lookup answers during deliveries (decision 4); the pin shown with the delivery — red → green → commit
- [x] 2.12 route-transforms "A replay sends the name the first delivery saw": a replay copies its delivery's pins — red → green → commit
- [x] 2.13 route-transforms "A version says which customers it was cleaned with": lookups answered during reads, pinned per read and shown with the version — red → green → commit

### The check

- [x] 2.14 project-commands "A changed transform with the same version is named": transform fingerprints in the catalog, the warning in `fcon check` (decision 6) — red → green → commit
- [x] 2.15 project-commands "A new transform version silences the warning" — red → green → commit

## 3. What no scenario drives — each arrives with the inner test that needs it

- [x] 3.1 The host's deliver frame answers the pieces it sent (change id, op, key, record) beside the outcomes, masked; the supervisor records outcomes and payloads per piece and refuses a piece whose source key the block did not hold
- [x] 3.2 The server builds source changes, not pieces: one per key, a delete carrying the key's last stored content and its stored pieces; the server no longer builds one change per stored row with index 0 only
- [x] 3.3 A reverse sends the pieces the ledger recorded, never rerunning the transform
- [x] 3.4 `fcon.lookup_pin` migration (expand-only; tenant-led indexes on delivery, version, dataset); its snapshot pin removed when the delivery ends applied, skipped, superseded or reversed, and when the version is sealed
- [x] 3.5 A lookup of a dataset name another tenant has, or none has, fails the transform naming the dataset, nothing more (Threats); tested
- [x] 3.6 The shared contract suite covers a split, a piece that disappears (kept), `Delete()`, a delete of a split key and a skipped delete, on both engines (the in-memory engine; the Postgres adapter comes with issue 54)
- [x] 3.7 The connector kit's `find()` by `change_id` for a split piece (#49 round 6, level 3) documented and tested
- [x] 3.8 Logs: a route transform's error with its route and kind; each lookup pin made, with dataset and commit number; pieces deleted by `Delete()` counted per block; never a record or key (tested)
- [x] 3.9 Docs: `docs/requirements.md` § 7 rows R4.1 and R4.3 (convention 18), `docs/architecture.md` (lookups at the pinned commit), the decorators' descriptions (a transform should not read the clock)
- [x] 3.10 Comment on issue 55 asking the owner to move derived datasets (R4.4) to issue 56 or after it, once the human agrees to post it
- [x] 3.11 `openspec validate route-transforms --type change --strict` before archive
