## 1. First-time setup: only what this change adds to `acceptance-tests/`

- [x] 1.1 An example package with a table of three stores on two source systems (A for store-01 and store-03, B for store-02), each with its own price destination; sales and prices flows; support to fill each store's source, take a store's system down and up, and move the clock past :05, :10 and :15

## 2. Step definitions: one task per scenario; each fails for the right reason, then passes, then commit

- [x] 2.1 flow-library "The catalog lists a slice per store"
- [x] 2.2 flow-library "Prices go to each store's own route"
- [x] 2.3 flow-library "A store without a source is refused"
- [x] 2.4 running-work "Stores on two source systems read in one run"
- [x] 2.5 running-work "Three stores read at five, ten and fifteen past"
- [x] 2.6 deliveries "Store 2's system is down"

## 3. What no scenario drives: each arrives with the inner test that needs it

- [x] 3.1 SDK `Slices` and `Slice` (decision 1): rows checked (names, twice, schedules); a dataset from a table is split by the field, `partition` beside it refused; a row without a source or destination refused where needed
- [x] 3.2 Fan-out in `Flow` (decision 4): a route per row, its name checked, transforms shared
- [x] 3.3 Catalog definitions: the dataset's rows with their sources, the flow's rows with their schedules
- [x] 3.4 Host read and in-memory engine (decisions 2, 6): the row's source; the field written on each record
- [x] 3.5 Migration (decision 3): `run.slice`, the scheduled-run index with the slice
- [x] 3.6 Plan (decision 3): a table's dataset planned per row, or the run's one slice; other sliced datasets still fail, saying why
- [x] 3.7 Scheduler (decision 5): an entry per row; resume and overlap per slice; two stores at one minute; the log line names the slice
- [x] 3.8 Docs: `docs/architecture.md`, `docs/requirements.md` § 7 rows R3.4 and R3.21 (convention 18)
- [x] 3.9 End-of-change checks (`outside-in-tdd` § Reconcile), review, videos to the Demos folder
