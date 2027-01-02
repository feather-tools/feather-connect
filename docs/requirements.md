# Feather Connect — requirements catalogue

What the product must do, for whom, and in which milestone. It is the source that feature issues are
filed from (issue #2). It holds no specs and no design: the spec of a capability is written by the
OpenSpec change that builds it, and a technology choice is made by the change that needs it (§11).

- **Status:** draft for the owner's review, 17-Nov-2026 (second pass: 36 requirements, a quality target and two decisions added; third pass: 4 requirements; fourth pass, from a full inventory of what was built: 21 requirements and 12 widened; fifth pass: 1 requirement and 1 widened; sixth pass, 18-Dec-2026: milestones split for a first production release).
- **Milestones:** **M1** is the first production release. **M1.1** hardens it. **M2** is good to have. **MX** is built only when a real need comes up; the design already leaves room for it. Each requirement names one (owner, 18-Dec-2026).
- **Numbers:** `G` goals, `P` people, `UC` use cases, `R` requirements (`R3.2` is the second of area 3),
  `HC` hard cases, `Q` quality targets, `D` decisions to make. A number is never reused.

## 1. Summary

Feather Connect is an open-source (MIT) integration hub. It moves data from one source to many
destinations, in batches and as events arrive, with one data model and one dashboard.

A flow is ordinary Python code. Developers and AI assistants write, review and test it like any
other code. Operators and AI agents watch every flow and act on it from one dashboard, an API and
a command line: read a business slice again, send history to a new destination, approve a posting,
pause a destination. It runs on a laptop with one command and needs one database in production.

It is a general-purpose product. Its core is built for no one organisation, vendor or industry.
Its built-in connectors are generic: JSON web APIs, Postgres and DuckDB. A connector for one
vendor's system is *ready-made*: it is kept and released apart from the product, installs like any
other package, and alone names the system it connects to (R13.16, R13.17).

## 2. The problem

- **Integration work is split across tool families that each solve one part.** Connector-rich
  commercial platforms are closed, costly and weak at replaying history. Batch loaders move tables
  but not application events. Streaming stacks are heavy to run. Durable-workflow engines make code
  reliable but have no data model or connectors. Batch orchestrators don't handle low-latency events.
- **Teams stitch several of these together with scripts.** Monitoring is scattered, and recovery
  means commands and SQL written by the few people who built the pipelines.
- **Work can't be addressed by business slice.** Tools think in rows and cursors, so "read one
  shop's sales for one day again" can't be asked for.
- **Reading and writing are coupled.** If a destination is down while a source can be read, the
  read is lost.
- **Awkward sources are common.** Tables with no change stamp, rows deleted for good, a key
  rewritten in place, rows that become visible late, rows back-dated into a closed period.
- **Vendor call limits are uncoordinated.** One cap is shared by every reader and writer of a
  system, and nothing shares it out.
- **Visual low-code flows are hard to diff, review and test,** and hard for AI to generate
  reliably.

## 3. Goals

| ID | Goal | Met when |
|---|---|---|
| G1 | One model for batch loads and application events | A scheduled extract, a webhook event and an API posting are all built from the same few concepts |
| G2 | Flows are code that developers and AI can write, review and test | On a fixed set of tasks, at least 80% of AI-written flows pass validation and their tests with no fix by hand |
| G3 | One dashboard to watch **and act** | An operator recovers a failed delivery, reads a slice again and replays history without a command line or SQL |
| G4 | Easy to run and keep running | A working demo is on screen within 5 minutes of a clean install; production needs one database |
| G5 | Safe across environments | Development, test and production run the same build with their own settings; a protected environment asks for a reason for every change and a second person for what can't be undone |
| G6 | Batteries included | The first release ships general-purpose connectors and flow templates (areas 13 and 1) |
| G7 | AI can operate the hub safely | An agent with a read-only token finds out why a delivery failed and can change nothing (M1); with more rights it asks, and a person approves (M2) |

**Not goals:** a visual flow designer; sub-second, very high-volume streaming; a hosted service; a
replacement for a data warehouse or reporting tools; API management; general business-process
management beyond approvals.

## 4. People

| ID | Who | Needs | Uses |
|---|---|---|---|
| P1 | Integration developer: writes and reviews flows and connectors, often with an AI assistant | A fast local loop, simulated sources, clear errors, tests, templates | Code, command line, dashboard |
| P2 | Operator: support and operations staff, juniors included | A clear picture of health, safe recovery in a few clicks, settings without code | Dashboard |
| P3 | Administrator: installs and upgrades environments | Simple deployment, users, secrets, call budgets, upgrades | Command line, dashboard |
| P4 | AI agent | Typed code interfaces, machine-readable command output, tools with clear rights | Code, command line, agent tools |
| P5 | Business owner of a process | Freshness, readiness, approval requests, alerts | Dashboard, alerts |
| P6 | Open-source contributor | A connector kit, a conformance check, a contribution guide | Code, repository |

## 5. Terms

| Term | Meaning |
|---|---|
| Connector | Code that reads from or writes to one kind of system |
| Connection | A connector set up for one environment, with its address and secrets |
| Dataset | A named stream of keyed records from one source |
| Record | One keyed item, such as an order with its lines. Its key is its business identity |
| Partition | A named business slice of a dataset, such as one shop on one day, with an explicit time zone. The unit that is planned, read again, checked and backfilled |
| Version | What one read of a partition produced: records added, changed and deleted. Sealed once and never changed. A *complete* version describes the whole slice |
| Change strategy | How a dataset finds what changed: by a change stamp, by comparing a whole slice with the last one, by reloading the slice, or by events pushed to it |
| Spool | Where versions wait, durably, until every destination has taken them |
| Route | One destination of a dataset: an optional transform, a sink, and how it writes |
| Delivery | One version on one route. The list of deliveries, the ledger, is each route's progress and its failures |
| Flow | The unit that is deployed: what it reads, where it delivers, and when it runs |
| Run / task | One execution of a flow, and the durable steps inside it |
| Readiness | "Complete through this point" for a dataset or a group of datasets |
| Budget | A shared limit on calls to a system, over one or more time windows, with a reserved share |
| Hold | Work waiting for a person's decision |
| Package | A versioned bundle of flows, installed into an environment and switched on flow by flow |
| Environment | One deployment: development, test or production. A *protected* one has extra safeguards |
| Tenant | A namespace for data, settings, users and budgets inside an environment |

## 6. Use cases

| ID | Use case | Example | Who | Milestone |
|---|---|---|---|---|
| UC-01 | Copy a database table to a warehouse, only what changed | An orders table to an analytics database | P1 | M1 |
| UC-02 | Pull a web API into a warehouse within a shared daily call limit | Invoices, list then detail, from an accounting service | P1, P2 | M1 |
| UC-03 | Send one source to many destinations | A price list to three sales channels | P1 | M1 |
| UC-04 | Receive webhooks and update an API within seconds | A new web order to an order system | P1 | M1 |
| UC-05 | Load files dropped in object storage | CSV or Parquet files to a database | P1 | M1 |
| UC-06 | Compare a warehouse query with last time and push only the differences | Today's effective price to a sales channel | P1 | M1 |
| UC-07 | Post business documents with approval and a way to reverse | A day's sales of one shop to a ledger | P1, P5 | M1 |
| UC-08 | Read a business slice again, or backfill a range, from the dashboard | One shop, one day | P2 | M1 |
| UC-09 | Replay history to a destination added later | A fourth sales channel | P2 | M1 |
| UC-10 | Find out why a delivery failed and fix it; follow one record by its key | "Where is invoice 1001?" | P2, P4 | M1 |
| UC-11 | Write a flow with AI, validate it, run it on simulated data, promote it | A new supplier feed | P1, P4 | M1 |
| UC-12 | An agent investigates with read-only rights | An agent explains last night's failures | P4 | M1 |
| UC-13 | Move a flow from development through test to production | Version 1.4 of the price flow | P1, P3 | M1 |
| UC-14 | Simulate a source for demos and testing, with faults on purpose | Duplicates, late rows, refused and slow calls | P1 | M1 |
| UC-15 | An agent acts within its rights, and asks in production | An agent asks for a retry; a person approves | P4 | M2 |
| UC-16 | Follow changes in a database as they are committed | New rows reach a destination in seconds, no polling | P1 | M2 |
| UC-17 | Reach a system that can only be called from inside a private network | A database behind a firewall | P1, P3 | M2 |
| UC-18 | Serve several tenants from one environment, kept apart | Two business units, each with its own connections and users | P3 | MX |

## 7. Requirements

In the order a person meets them. **M** is the milestone. **Issues** are the GitHub issues that build
the requirement. **Status** is **Done** (every issue is closed and the specs show it built),
**Partial** (some of it is built; the words after say what is missing), **Planned** (an issue exists,
nothing is built) or **None** (no issue builds it yet). A Planned row may add what its issue leaves out.

The change that closes an issue updates the Issues and Status of its requirements in the same PR (`AGENTS.md` § Project, convention 18).

### Area 1 — Writing a flow

| ID | Requirement | M | Issues | Status |
|---|---|---|---|---|
| R1.1 | A flow is Python code. There is no proprietary language, markup or visual format. | M1 | #50 | Done |
| R1.2 | A dataset is declared by its source, its key, how it is partitioned, how change is found, and optionally its shape. Behaviour beyond the defaults is added in code, not through a growing list of switches. | M1 | #50 | Done |
| R1.3 | A command starts a new flow or a new connector with code, settings and tests, optionally from a template. | M1 | #52, #59 | Partial: no templates to start from yet (#59) |
| R1.4 | A flow runs once on the developer's machine, in one process, against in-memory or simulated systems. | M1 | #51, #52, #271 | Done, another way than first written (the owner, 30-Dec-2026, #271; ADR 0065): `fcon test` runs flows in one process against in-memory systems, and `fcon dev` runs one once on a hub of the developer's own, through a server and a worker as in production. There is no run without a server |
| R1.5 | A command checks a project without running it (references, budgets, partitions, shapes, settings, names shared by two flows, cycles among derived datasets or waiting flows) and answers in a form a program can read. Warnings do not fail it. | M1 | #52, #57, #46, #180, #55, #37 | Partial: settings checked against an environment (#57); no budget (#180), derived-dataset, readiness-wait or installed-package checks yet |
| R1.6 | A test kit lets a flow's tests load source records, run the flow, and check what each destination received, the ledger and the holds. | M1 | #51 | Done |
| R1.7 | Templates for common flows can be copied into a project and then edited freely: table to warehouse, API to warehouse, files to database, webhook to API, and a fan-out demo. | M1 | #59, #125, #253 | Partial: `fcon new --template <name>` copies an installed template package into a new project of the developer's own, and CI copies and checks every template (#125). Three generic templates, each runnable on copy on the built-in connectors: `table-to-warehouse`, a Postgres table into DuckDB or MotherDuck; `api-to-warehouse`, a JSON web API's list, by pages and changed-since, into DuckDB or MotherDuck; `webhook-to-api`, a record a signed webhook names fetched from one API and written to another (#59). The fan-out demo is covered by `erp-materials-to-pos` (two destinations) and `pos-sales-posting` (three) (#243). Files to database moved to M2 (#253) |
| R1.8 | A template for comparing a warehouse query and pushing the differences. | M2 | — | None |
| R1.9 | Settings are layered: defaults in code, then the project, then the environment. The dashboard shows each value in force and which layer set it. | M1 | #34, #50, #105, #87 | Partial: layers and values built; a connection's values in force with their source on the command line (#105); no dashboard view (#87) |
| R1.10 | A validation error says what is wrong and how to fix it. | M1 | #50, #52 | Done |
| R1.11 | A developer can query a dataset's stored data with plain SQL, read-only, from the command line: its versions, what each contained, and its current state, as ordinary tables. The same rights apply, personal fields are masked unless the developer has the grant, and each query is audited. For reporting, the data is delivered to a database the team queries with its own tools. | M2 | #83 | Planned |

### Area 2 — Packaging and deploying

| ID | Requirement | M | Issues | Status |
|---|---|---|---|---|
| R2.1 | Flows are deployed as a versioned package, built in the team's own repository. Packages are the only way to deploy. | M1 | #65 | Built: one package file, built (`fcon build`) and published (`fcon publish`) into the registry (#65), installed from it (`fcon install`, #67), and hosted by workers from the registry when switched on (`fcon switch`, #68) |
| R2.2 | The server has a package registry built in. A team's own package index can be added beside it. | M1 | #65 | Done: the registry in Postgres, per tenant, behind one storage interface; an administrator lists the package indexes, PyPI by default (#65) |
| R2.3 | Installing checks the package and stores it. Its flows start switched off. | M1 | #67 | Built: a worker loads the version from the registry alone, and the server checks its answer and records the catalog, new flows off (#67) |
| R2.4 | Each flow is switched on and off per environment. Runs in progress finish. Switching on another version replaces the current one, and going back works the same way. | M1 | #68 | Built: each flow keeps its on or off switch per environment across a switch; `fcon switch` replaces the switched-on version once a worker has started the new one, and going back is the same command; runs started finish on their version (#68) |
| R2.5 | Installing, upgrading, going back and switching off need no restart, and other packages keep running with no run lost or doubled. | M1 | #68 | Built: workers host installed versions beside one another and switch without a restart, other packages untouched; a run keeps its version, and the queued work of a flow the new version drops is cancelled, never doubled (#68) |
| R2.6 | Every name a package brings carries the package's name, so two packages can't clash. | M1 | #34, #67 | Built: catalog names are prefixed (#34); an install refuses a name outside the package or the catalog holds for another (#67) |
| R2.7 | A package is promoted from one environment to the next by its checksum, so what was tested is what runs. Each environment shows which version of the code every flow runs. | M2 | #69 | Planned |
| R2.8 | A package can be signed, and an environment can refuse unsigned ones. A version installed before signing was required is checked again when it is switched on. | M2 | #69 | Planned |
| R2.9 | A flow's schedule can be changed, and the flow switched off, per environment without a new package version. | M1 | #34, #44, #68 | Built: the scheduler acts on a flow's schedule and switch (#44); a flow's switch is kept across version switches without a restart (#68) |
| R2.10 | A command shows how flows and settings differ between two environments before promoting. | M2 | — | None |
| R2.11 | A package records the exact versions of everything it depends on, so an install runs what was tested. Each package runs in an environment of its own, so two packages can need different versions of a library. | M1 | #65, #67 | Built: the lock pins every library with its hashes, and publishing keeps each one, checked (#65); a worker builds each version an environment of its own from exactly those files (#67) |
| R2.12 | A token can be limited to publishing: it can add a new version and nothing else. A published version is never replaced; it can be withdrawn. | M1 | #34, #65, #67 | Built: a token that may only publish; a published version number is never reused (#65); a version is withdrawn, never chosen or installed again (#67) |
| R2.13 | A version is checked by loading it in isolation before it can be switched on; one that fails the check can't be. | M1 | #67, #68 | Built: an install loads the version in a process of its own, with a time limit and an output cap, and refuses it when it fails (#67); only an installed version that is not withdrawn can be switched on, its code loaded again by the worker that starts it (#68) |
| R2.14 | A package can be installed from a file, behind the same checks, where the registry can't be reached. | M1 | #65 | Built: a file built with its libraries publishes with no index, behind the same checks (#65), and installs from the registry like any other (#67) |
| R2.15 | A version can be uninstalled only when none of its flows is switched on. Its history stays. | M1 | #67, #68 | Built: uninstalling is refused while unfinished work uses the version or it is switched on, and keeps its catalog, runs, data and audit (#67, #68) |
| R2.16 | Installing checks a package's size, checksum, description, product compatibility and pinned dependencies, and names the check that failed. Without a version, the newest one not withdrawn is installed; trial versions only when asked for. | M1 | #65, #67 | Built: publishing checks the size, checksum, description, compatibility and pinned libraries, naming the check that failed (#65); without a version an install takes the newest not withdrawn by Python's version order, trial versions only when asked for (#67) |
| R2.17 | A package's code runs with no access to the server's secrets, users, tokens or audit log, nor to another package's secrets. A package that hangs or floods its output while being checked is stopped. | M1.1 | #45, #53, #66, #67, #76 | Partial: hosts kept apart; the install's load check is stopped past its time limit and its output capped (#67); on a production worker each host its own pool user with no right, private folders and limits, a worker refusing to start without it unless run unisolated on purpose, shown and audited (#66). Hosts still reach the network (M1 limit). The deployment host's check (`fcon worker --check-isolation`) is for the owner to run. Still missing: a limit on the lines a running host prints, and the other bounds of #76 |
| R2.18 | A package that keeps failing to start is shown as failing and restarted after a pause; the version before it keeps serving meanwhile. | M1 | #45, #68 | Built: a failing host is retried (#45); a switch's failed starts are counted with their error, each worker waiting 1 to 10 minutes between tries, the switch failed after 10, the version before it serving meanwhile; `fcon packages` shows it (#68) |
| R2.19 | A run finishes on the code it started on, whatever version is switched on meanwhile. | M1 | #45, #68 | Built: a task runs on the version it names, and workers host every version unfinished work uses (#45, #68) |
| R2.20 | A flow that waits on another package's data can be switched on only once the flow producing that data is on; the refusal names it. | M1 | #68 | Built: switching on a flow, or a version, whose flow waits for another package's flow that is off or gone is refused, naming it, both ways (#68) |
| R2.21 | Going back is possible only to a version that has served before. | M1 | #68 | Built: a version older than the switched-on one can be switched on only if it has served here (`first_served_at`, #68) |

### Area 3 — Moving data

| ID | Requirement | M | Issues | Status |
|---|---|---|---|---|
| R3.1 | One dataset is delivered to any number of routes. Each route moves on, fails and recovers on its own. | M1 | #36, #82 | Done: deliveries per route, each on its own (#36), delivered by deliver tasks on workers (#82) |
| R3.2 | Change is found by a change stamp with a look-back; by comparing a whole slice with the previous one, which also finds rows deleted for good; by reloading the slice; or by events pushed in. A custom strategy can be written in code. | M1 | #35, #50, #37, #58, #82, #206 | Partial: comparison and change stamps run end to end on workers (#82); events pushed in, kept, fetched and sealed (#37); received by webhook, and a pushed dataset compared in full on its schedule through `list_all()` (#58); a comparison finds a row deleted for good only by asking its source for it by key, and a source without `fetch` deletes nothing in a full read, with a warning from `fcon check` (#206) |
| R3.3 | A dataset read by change stamp can also be compared in full on a schedule, to catch what the stamp missed. | M1 | #44, #82, #164, #207 | Partial: a polled dataset declares `compare=Compare(schedule=...)`, compared in full on its own schedule, a dataset setting an operator changes, clears or switches off, while its polls go on (#207); a comparison started now by an operator is left (#227) |
| R3.4 | Partitions name business slices with an explicit time zone. They are the unit of planning, reading again, checking and backfilling. | M1 | #35, #50, #82, #94, #207, #250 | Partial: declared and stored; a dataset's one slice planned on workers (#82); a table's slices, a row each, planned, read and scheduled per row (#94); a dataset split by its key's hash is read once through its whole slice, each record sorted into its bucket, and compared in full over every bucket (#207); a polled dataset split by a day, a month or a value, read once, with records moving between slices, is left (#250); `Full()` with `partition=` is not built yet |
| R3.5 | Each read produces a version that is never changed afterwards. Versions are kept for a set time. | M1 | #35, #126 | Partial: versions kept unchanged; keeping times default to 180 days, nothing expires yet (retention is #126) |
| R3.6 | Reading never waits for a destination. What was read is stored durably first, so a destination being down can't lose a read. | M1 | #35, #82, #36 | Done: versions stored, sealed by seal tasks and delivered from storage by deliver tasks on workers (#82) |
| R3.7 | A route applies the versions of a partition in order. Pushed datasets keep the order per key. Optionally a newer whole document replaces an older one that failed. | M1 | #36, #37 | Built: versions in order per route and slice, superseding (#36); a pushed record's events in the source's order, an older one never overwriting the newer kept (#37) |
| R3.8 | A record that hasn't changed since it was last seen is not delivered again. | M1 | #35, #36, #209 | Done: a dataset's `fingerprint_exclude` leaves out fields that change on every read, such as a read time (#209) |
| R3.9 | A complete read that returns nothing fails unless the dataset allows an empty slice, so an empty answer can't wipe a destination. | M1 | #35 | Done |
| R3.10 | A record that moves from one slice to another is an update. It leaves no stale copy and is not deleted and re-created. | M1 | #35, #36 | Done |
| R3.11 | Any version still kept can be replayed to a route. Replaying an older version while a newer one exists is refused, naming the newer one. A route added to a live flow first receives the latest state of each slice, then follows live. | M1 | #36 | Done |
| R3.12 | A route writes by updating by key, by appending with history, by replacing a whole slice at once, or as a business operation (R6.6). | M1 | #50, #36, #82, #209 | Partial: written by deliver tasks on workers (#82), the only sender since `fcon data deliver` went (#209); how a route writes is said once, by its destination's write mode, and a destination that doesn't say is refused (#209); business operations are R6.6 |
| R3.13 | Readiness is tracked per dataset and per group of datasets. It can start a flow or make it wait, once per period, and never holds up routes that didn't ask. Data arriving after a period closed is run again, warned about or ignored, as the flow says. | M1 | #37, #44 | Built: flows wait per period and split value, start once, late data run again once, warned or ignored (#37) |
| R3.14 | When a dataset's shape changes, added fields pass; dropped fields and changed types wait for a person. The rule can be stricter or looser per dataset or route. | M1.1 | #116 | Planned: moved to #116 (owner, 17-Dec-2026) |
| R3.15 | Changes committed to a database are followed as events. M1's event model is designed to take them (D-04). | MX | — | None |
| R3.16 | Very large reads and long archives can be spooled to object storage instead of the database. | M2 | — | None |
| R3.17 | A sink that accepts work and confirms each record later is supported; records it turns down then are set aside like any other. | M2 | — | None |
| R3.18 | Partitions can be by day or month in a time zone, by fields, by a combination, or by a hash that spreads keys while keeping each key's order. A custom scheme can be written in code. | M1 | #35, #50 | Done |
| R3.19 | Readiness distinguishes *read* through a point from *delivered to a named route* through it. It can be split by a field, so each value (each shop) is ready and starts its flow on its own. A source can say a period is closed. A flow can ask not to be started more often than a set interval. | M1 | #37, #44 | Partial: read through and delivered through, split by a field, an operator closes a period, not more often than the readiness interval (#37); a source closes a period with `closed_through` on a block (#58) |
| R3.20 | A long read that is interrupted resumes from where it had got to. | M1 | #35, #53, #82 | Partial: read positions stored; a read on workers tried again starts from the last sealed position (#82); resuming mid-read missing |
| R3.21 | When a run reads several slices in full, deletes are decided only after all of them are read. | M1 | #35, #43, #82, #94, #207 | Partial: sealing together built and run by seal tasks on workers for one slice (#82); a run of every row of a table reads each slice and seals it with its own deletes (#94); a comparison of a dataset split by its key's hash is one read complete over every bucket, its deletes decided after all are read (#207); splits by a day, a month or a value are left (#250) |
| R3.22 | When one read holds two copies of a record, the last one counts. | M1 | #35 | Done |
| R3.23 | Another system can ask for a dataset's data on demand, read-only: the latest record by its key, and the records changed since a point it got earlier, so it can catch up from where it left off. Each answer says which version and time it comes from. The same rights, tenant checks, masking of personal data, rate limits and audit apply as everywhere else. Each such caller is a route of its own whose destination collects the data: the ledger knows what it has collected, data it hasn't collected yet is kept for it, and the dashboard shows when it falls behind. A caller that falls behind past the keeping time is told so and starts again from the current state. Its token sees only the datasets it is given. | M2 | — | None |
| R3.24 | The hub can stand between two systems as a middleman. A flow package declares an endpoint: what it accepts, what it answers, and the code that calls the other system and transforms the answer, so the caller never needs to know that system. The caller waits for the answer within a set time limit, or gets a clear failure. A write through an endpoint takes the caller's idempotency key, so a retry takes effect once. An endpoint may answer from a dataset's stored copy instead of calling the other system. It uses the same connectors, call budgets, rights, tenant checks, masking and audit as everything else. Writes that must never be lost are better sent as webhooks, which are stored at once and delivered reliably. | MX | — | None |
| R3.25 | The hub keeps, for each route, the id a destination gave each record, against the record's key, so a later change updates that same record there instead of creating another. Ids come from the destination's answers. They can be looked up and corrected by an operator, and are kept while the dataset exists. | M1 | #36 | Done |
| R3.26 | A route can wait until a related record has reached the same destination: an order's lines after the order, a customer before their orders. The route names the related dataset and the key that links them; a record whose parent hasn't arrived waits, visibly, and goes once it has. Routes that don't ask are never held up. A route that replaces whole slices can't wait for a parent: the code is refused, and so is a switch to a version published with one (#202). | M1 | #36, #202 | Done |
| R3.27 | Documents and other large files attached to records, such as invoices' PDFs, pass through the hub, kept in object storage (R3.16). | MX | — | None |
| R3.28 | A dataset can subscribe to an event bus or a change stream (a business application's events, a message broker, a database's change log): it holds the connection, takes events in order, and resumes from its replay position after a restart. When the bus no longer holds the events since that position, the gap is reported and the scheduled full comparison (R3.3) catches up. | MX | — | None |
| R3.29 | Another system can subscribe itself to the hub's events (a record delivered, a record changed in a dataset), naming where to send them and which datasets and kinds of event; each subscription is a route of its own, with the same guarantees, keeping times and history, and its token sees only the datasets it is given. | MX | — | None |
| R3.30 | Events in and out can use the CloudEvents format, the open standard for an event's envelope (its id, source, type and time), so no custom code is needed to read or write one. | MX | — | None |
| R3.31 | The events the hub publishes have a declared, versioned shape. Adding a field keeps the version; a change that would break a subscriber is a new version, and the old one goes on until no subscriber uses it. | MX | — | None |
| R3.32 | A destination that sends statuses over time (received, then processed, or failed hours later), as business documents exchanged with an application often do, keeps each delivery's state up to date from those statuses; a failure that arrives later fails the delivery, which can then be retried like any other. It extends R3.17. | MX | — | None |
| R3.33 | Request and reply over events: a flow sends a request as an event and waits, within a time limit, for the reply that names it. | MX | — | None |
| R3.34 | A record is deleted only once its source says it is gone. However a delete is found (a full comparison, a webhook, a manual sync), one record or thousands, the hub first asks the source for that record by its id, before anyone is asked to approve the delete; an error or no answer never counts as gone. A connector that can't fetch a record by its id can't delete, except by an event that itself says the record was deleted: that is the source's own word (owner, 25-Dec-2026). | M1 | #205, #206, #208, #213 | Done: the Postgres (#205) and DuckDB (#213) sources fetch a record by its id, with the connector kit's check; a full read or comparison asks its source by key for each record its list lacked, deletes only what it says is gone, keeps one with an error or no answer, and fails for good when more than 50 of the first 100 are still there; sealing infers no delete; without `fetch`, only an event that says a record was deleted deletes it (#206); a sync by id deletes a record the hub held only when the source's fetch says it is gone, and an error leaves the id waiting (#208) |
| R3.35 | One dataset can be fed by several triggers at once: a scheduled poll, webhooks, a scheduled full comparison, and an operator's sync by id. Each leads to the same steps after it: the record fetched, sealed into the dataset, then each route's transform, approval and delivery, written once (owner, 25-Dec-2026). | M1 | #164, #205, #206, #207, #250 | Partial: each task carries its trigger, and a flow runs an operator's work, then webhooks, then the poll, then the full comparison, each getting a turn, and an event sent whole to a dataset whose source fetches is fetched by its key (#205); a pushed dataset's webhooks are fetched and sealed while its full comparison runs, each copy ordered by tickets so the newest wins (#206); an operator's sync by id of a pushed dataset goes into the same inbox and the same event seal (#208); a polled dataset declares webhooks (`pushes=`) and a full comparison (`compare=`), each fetched, sealed and delivered as one version whichever trigger brought it, and a sync by id of such a dataset, unsplit or split by its key's hash (#207); one split by a value, a day or a month is left (#250) |

### Area 4 — Transforming

| ID | Requirement | M | Issues | Status |
|---|---|---|---|---|
| R4.1 | Each route can change, leave out or split records one at a time, or change a batch at a time as a table. | M1 | #55 | Done |
| R4.2 | A batch can be transformed with a SQL query. | M2 | #56 | Planned |
| R4.3 | A transform can look up another dataset's latest state. One delivery uses one state of it throughout, and records which. | M1 | #53, #55 | Done |
| R4.4 | A dataset can be a query over other datasets, recomputed on a schedule, so a change that takes effect on a date is delivered on that date. | M1 | #56 | Planned: #56 moved to M2 for SQL transforms; this part is split out of it when an M1 flow needs it |
| R4.5 | Records are checked against a declared shape. Invalid ones are set aside with the reason while the rest go on; a flow can ask for the whole version to fail instead. | M1 | #50, #53, #36 | Partial: refused records set aside per route (#36); failing a whole version on an invalid record missing |
| R4.6 | A dataset that is a query over others can itself be partitioned. | MX | — | None |
| R4.7 | A query can read only the batch and the datasets it names, never files or web addresses. | M2 | #56 | Planned |

### Area 5 — Starting and scheduling

| ID | Requirement | M | Issues | Status |
|---|---|---|---|---|
| R5.1 | A flow starts on a calendar schedule with a time zone, at a fixed interval down to seconds, or by hand from the dashboard, the command line or the API. | M1 | #44, #87, #98 | Partial: cron schedules in a time zone and intervals from one minute (#44); under a minute is #98; by hand is #87 |
| R5.2 | A flow starts when a webhook arrives. | M1 | #58, #37 | Done: a signed webhook's events are kept at once and delivered within seconds in their flow's day's run (#37, #58) |
| R5.3 | A flow starts when the data it needs is ready (R3.13). | M1 | #37, #44 | Built: a flow starts when its data is ready (#37) |
| R5.4 | A backfill over a range of partitions is previewed before it runs, and runs within limits on parallel work and call budgets. | M2 | — | None |
| R5.5 | A flow or a single route can be paused and resumed. | M1 | #44, #36 | Done |
| R5.6 | A connection can declare the hours it may be read or written. Work outside them waits, visibly, and runs when the hours open. | M1.1 | #44 | Planned |
| R5.7 | A flow starts on database change events (R3.15). | MX | — | None |
| R5.8 | When a flow is due while its last run is still going, it queues, skips or cancels the earlier run, as the flow says. | M1 | #43, #44, #209 | Done: every start, scheduled, by hand, by readiness or a day's run, goes one way, so two starts of one flow at once decide in turn (#209) |
| R5.9 | After downtime, the missed starts are caught up as one run or one by one, as the flow says. | M1 | #44 | Done |
| R5.10 | A flow that polls every few seconds shows as one run a day, with each poll inside it, so the list of runs stays readable. | M1 | #43, #44, #98 | Partial: day runs built; polls inside them are #98 |
| R5.11 | With several servers running, exactly one schedules. | M1 | #44 | Done |
| R5.12 | A pause can be given an end, after which it lifts by itself. | M1 | #44 | Done |
| R5.13 | Schedules and readiness can follow a business calendar: working days and public holidays, per environment. | MX | — | None |
| R5.14 | An operator syncs records by their ids, at most 100 at a time, or starts a full comparison, from the dashboard, the command line or the API; it goes ahead of scheduled work. A force push sends a record that hasn't changed again, with a reason, to the routes chosen, and still goes through their approval rules (owner, 25-Dec-2026). | M1 | #164, #205, #208, #207, #227 | Partial: work started by hand is claimed first, with a place and a share of the budget kept for it (#205); sync by id, up to 100 ids, answered changed and sent, no change or not found, and force push with a reason to the routes chosen, through their approval rules, from the dashboard, `fcon datasets refresh` and the API, for a dataset fed by events whose source fetches by key (#208). a polled dataset that declares `pushes=` or `compare=` and whose source fetches (#207). Left: full comparison now (#227) |

### Area 6 — Reliability

| ID | Requirement | M | Issues | Status |
|---|---|---|---|---|
| R6.1 | Killing any process loses no work that was acknowledged. | M1 | #43, #82, #47, #254, #255, #256, #257, #258 | Partial: leases and reclaim built; plan, seal and deliver tasks end with their effect in one fenced transaction (#82); a delivery behind another is woken as the one in front ends (#254); a worker gives a task up by its own clock and its package's process ends with it, sending nothing late (#255, #256); a frozen scheduling server is taken over within a minute (#257). Proven by the crash tests and the weekly durability run (#47); a delivery whose worker dies three times fails, saying what to do, and an event whose seal kills its worker each time is set aside after the third, its slice's other events going on (#202 group 2, #258). What is left: a posting shown late can be made twice (#220) |
| R6.2 | Failed calls are retried with growing, randomised waits that honour what the other system asks for. Steps have time limits. | M1 | #43, #45, #82 | Done: reads, seals and deliveries retried with growing, randomised waits that honour a retry-after; a time limit per kind of task (#82) |
| R6.3 | Each version takes effect on each route once, even if a process dies between writing and recording it. | M1 | #36, #82 | Done: blocks recorded once with idempotency keys (#36), on workers by deliver tasks (#82) |
| R6.4 | Nothing fails silently. Every scheduled start and every delivery is recorded, skipped ones too, with the reason. | M1 | #43, #44, #36 | Partial: runs, tasks and every delivery recorded, skipped ones with the reason; skipped starts with theirs (#44) |
| R6.5 | Call budgets are named and shared across flows and routes, with several windows at once (per second up to per day) and a share reserved for high-priority work. Reaching a limit is a visible wait, not a failure. | M1 | #46 | Done: budgets on datasets and routes, an operator's limits per window and reserved share (`fcon budgets`), blocks taken against every window at once, the `call-priority` setting, waits shown on the run's page and resumed where they stopped (call-budgets; its scenarios, HC-07 and HC-08 among them, run in CI). The budgets page is R7.7 |
| R6.6 | A route that performs business operations must be safe to repeat and able to reverse what it did. An operator can reverse a delivery. | M1 | #36, #202 | Done; an undo the destination refuses for good is tried again or given up by an operator, with a reason, on its page, in the API and with `fcon deliveries` (#202 group 2 D) |
| R6.7 | A route can require approval always, per environment, per record, per group, or by rule: a kind of change (such as deletes), a value that moves more than a set share or amount from the destination's current value, a value out of bounds, a change to named fields, a new key, or many deletes at once. The route's code sets the default and the operator changes it per environment. Records that need it wait; the rest go on. | M1 | #36, #92, #103, #119, #171, #188, #198, #266 | Done: built by #171's approval gate: the modes (every delivery, every record, by group, exceptions, never, watch), every rule, the flow's own precondition and the mass-delete guard, set in the code and changed per environment by the operator, a required one only made stricter; only what matches waits. The operator changes them on the route's What waits page, where a value can be tried on the last 7 days' changes before it is saved, and the approver decides on the Holds pages (#188). There, every delete, new record and update, and the flow's own code, are tick boxes, any number at once, and a rule is made by choosing its column, condition and value; rules are written with symbols (`price change > 30%`, `price < 1.00`) alone (#198, #266) |
| R6.8 | By default one writer works on a route's partition at a time; parallel work is configurable. | M1 | #43, #36 | Partial: one writer per route and slice (#36); parallel work not configurable yet |
| R6.9 | After a database restore, versions whose stored data is gone are marked lost, not silently skipped. | M1 | #35, #36, #267 | Done |
| R6.10 | A problem with one record sets that record aside. A problem with a whole version (a refused sign-in, a missing destination) fails or holds that delivery, which stops only its own partition on its own route. | M1 | #36, #82 | Done: records set aside, deliveries failed or held per slice and route (#36), on workers by deliver tasks (#82) |
| R6.11 | A business operation interrupted part-way resumes without repeating the part already done. | M1 | #36 | Done |
| R6.12 | Work that could never fit within its budget fails at once, naming the budget, instead of waiting for ever; work that fits over several windows waits and carries on (the owner, 23-Dec-2026). | M1 | #46 | Done: one call over the shortest window fails its read, delivery or fetch at its first try; a read needing more calls than a window waits and resumes from its cursor, and a delivery's or a seal's batch is cut to fit the window (call-budgets) |
| R6.13 | One flow failing never stops other flows from starting. | M1 | #43, #45 | Done |
| R6.14 | Approving a hold sends exactly what the approver was shown. A newer change for a waiting key waits behind it (owner, 23-Dec-2026). A hold never times out into a send: it keeps waiting and alerts; deletes, many deletes and protected environments are never approved automatically. | M1 | #119, #171, #209, #202 | Partial: an approval sends the change as it was kept, in its original order, and one whose value changed at the destination since waits again (#171), read back by one reader and sent by one sender for both sizes of hold (#209), a slice's replacement also in the fields it would clear, and a delivery with records behind a waiting group is judged as it is sent (#202); later changes of a waiting record or group wait behind it; a hold is marked waiting too long after `hold-alert-after`, with no alert sent yet (#127) |
| R6.15 | Work that can't make progress is never left looping or waiting forever: it is stopped, shown as a lasting failure or a visible state, and the operator is told what is wrong and what to do (the owner, 23-Dec-2026). | M1 | #46, #179, #202, #206, #282, #254, #255, #256, #257, #258, #264 | Partial. Built: call budgets (#46); a read that never fits its time limit fails, saying what to do, and a switch leaves no delivery waiting (#179); a read that waited for ever for a slice a killed command held goes on once that command's lease runs out (#202's item 2), and a record that keeps changing while it is read is asked for again with a growing wait, then set aside, saying so (#206), and a first load of 100,000 records seals in seconds instead of overrunning its time limit and starting again for ever (#282); #202 groups 1 and 3: every database connection has a connect limit and probes its line, a hung lease renewal gives its task up by the worker's own clock, a frozen scheduling server is taken over and nothing scheduled for three minutes is logged as an error, a database error that never clears fails its task after `FCON_WORKER_DATABASE_RETRY_FOR` saying what to do, and a delivery behind another takes no worker's place (#254 to #257). #202 group 2: an event whose seal is lost three times is set aside, a delivery whose task failed for good fails too, events of a dataset no longer in the code are set aside, and a stuck undo is tried again or given up from its page or the API (#258); a read waiting for a read stuck open spends a try and then fails, naming it (#264). Left: a check of the rest of the product against it |

### Area 7 — Dashboard: watching

| ID | Requirement | M | Issues | Status |
|---|---|---|---|---|
| R7.1 | An overview shows failures, stale datasets, budget use, workers, waiting holds and alerts. | M1 | #86, #177 | Partial: failed runs, workers, waiting work and holds (#86); failed deliveries, records set aside and flows that wait, and a page of each budget's use (#177); stale datasets and alerts in M1.1 |
| R7.2 | A list of flows and a page per flow: a picture from sources through routes to destinations, the settings in force and where each came from, and the code version. | M1.1 | #173, #177 | Done: a list of the flows (package version, switch, schedule in force and its source, last run) and a page per flow with every setting in force and its source, its switch, schedule and time zone changed there (#173); the picture from sources through routes to destinations, of one flow or of all (#177) |
| R7.3 | A grid shows every dataset, partition and route over time, and opens into detail. | M2 | — | None |
| R7.4 | Runs and their tasks: timeline, inputs, logs, attempts, and the records each task read or wrote. A planning task that succeeded at its first try is shown as one line; one that failed or was retried keeps its row, with why. | M1 | #86 | Done |
| R7.5 | The delivery ledger, and failures grouped by error. | M1 | #36, #174, #209 | Done: `fcon data deliveries` (#36); a route's page lists its deliveries, narrowed by state, and groups the failed ones by error; a delivery has a page (#174); a delivery being tried again shows the try it was, its last error and its next try, and the error table counts those apart from the failed ones (#209) |
| R7.6 | One record followed by its business key across versions and routes; two versions compared; sample values masked. | M1 | #35, #36, #175, #209 | Done: on the command line (#35, #36) and the Data pages (#175), where two versions of a slice are compared field by field, up to 200 versions apart, and personal fields show `****`; an operator sees why a record's delivery failed, is tried again or was refused, a viewer only how it stands (#209) |
| R7.7 | Pages for records set aside, holds, budgets, readiness, connections, secrets (never shown once set), packages and registries, users, and search. | M1.1 | #87, #173 to #177, #188, #189 | Done: connections and secrets (#87); packages, their versions installed and switched on there (#173), and published there from a file (#189); records set aside (#174); registries and users (#176); budgets, readiness and search (#177); holds (#188) |
| R7.8 | The audit log, filtered by who, what and which item. | M1 | #12, #176 | Done: the audit log (#12), and its page for an administrator, narrowed by who, action, kind and item (#176) |
| R7.9 | Every view has an address that can be shared; filters are part of it. | M1.1 | #173 to #177, #188 | Done: every page has an address of its own, and what it is narrowed to and its place in a list are part of it |
| R7.10 | Pages that only show information work with JavaScript off. | M1 | #4 | Done |
| R7.11 | Light and dark themes, and a keyboard command menu. | M1 | #4 | Partial: follows the computer's light or dark; no switch or command menu |
| R7.12 | Views of freshness against a target and of unusual volumes. | MX | — | None |
| R7.13 | One page summarising several environments, each opening its own dashboard. | MX | — | None |
| R7.14 | The workers connected, the code version each runs, and when each was last heard from. | M1 | #45, #173 | Done: `fcon workers` (#45) and the dashboard's Workers page (#173) |
| R7.15 | A task's log and the dashboard's charts come from the product's own stored data; no separate logging or metrics system is needed. | M1 | #86 | Done |
| R7.16 | A partition is shown in business words ("Shop 12 · 18 Oct"), not as a key string. | M1 | #35, #175, #209 | Done: business names (#35), shown on the Data, route, delivery and Holds pages (#174, #175, #188); a part that is personal shows `****`, on the Data pages for everyone, on the others without the personal-data right; a dataset's `partition_labels` names its slices from the records read (#209) |
| R7.17 | A run that delivered nothing says why: nothing had changed, or the flow was paused, or it was waiting. | M1 | #44, #36, #86 | Partial: delivery reasons (#36) and a skipped run's reason (#44) recorded; a run's page shows its tasks' states and errors (#86), not yet the reason in words |
| R7.18 | Every page shows which environment it is, who is signed in with which role, and whether the server, the database and the workers are well, with the product's version. | M1 | #4, #12, #16 | Partial: environment, user and role shown; no health or version |
| R7.19 | A delivery shows each attempt, and what the destination answered for each record, with secrets removed. | M1 | #36, #174, #188 | Done: `fcon data follow` (#36); a delivery's page shows its attempts, what the destination answered for each record, and what was sent, its values only to a person with the right to see personal data (#174, #188) |
| R7.20 | A flow found running on two versions of the code at once is flagged. | M2 | — | None |
| R7.21 | A run's whole log on one page: every task's lines in the order they were written, each naming its task, partition and route and linking to that task's own log. It can be narrowed to warnings and errors, and is paged. | M1 | #86 | Done |
| R7.22 | Pages that work on a narrow screen, such as a phone's. Operators use the dashboard on laptops, desktops and larger monitors, so it is built and checked at 1280 px and wider, with no work for narrow widths until this is brought forward (owner, 21-Nov-2026 and 19-Dec-2026). | MX | — | None |
| R7.23 | Record counts for each flow, dataset and route over a chosen period (today, the last 24 hours, a given day): records received, of which new, changed, deleted and unchanged (not sent again); and per route, delivered, already current at the destination, set aside, waiting for approval or a parent, and failed. The overview shows the totals and the flow page splits them by route, from the product's own records. | M1 | #35, #36, #177 | Done: a page counts today (UTC), the last 24 hours or a chosen day by flow, dataset and route, and the overview shows today's totals (#177); the unchanged records of a read made from the command line are not counted |

### Area 8 — Dashboard: acting

| ID | Requirement | M | Issues | Status |
|---|---|---|---|---|
| R8.1 | Run now, read partitions again, backfill, cancel. | M1 | #87 | Partial: Run now on the runs of one flow and Cancel run on a run's page, audited, at the version read, with a reason in a protected environment (#87); read partitions again, with backfill, in M1.1 |
| R8.2 | Retry, skip, set aside and replay deliveries, one or many, with a preview of the effect first. | M1 | #43, #57, #36, #209, #202 | Partial: retry, skip and supersede on a delivery's page, in the API and with `fcon deliveries`; replay and reverse in the API and with `fcon deliveries`; a stuck undo tried again or given up on its page, in the API and with `fcon deliveries` (#202); each audited with who did it and its reason, the only ways left since the `fcon data` commands that moved deliveries went (#209); no preview or many at once |
| R8.3 | Approve or reject a hold, with a reason, for one record, a selection, a group or the whole hold, after seeing what the source sent, what will be sent and what the destination has now, side by side. | M1 | #36, #111, #120, #171, #188 | Done: `fcon holds show` gives each waiting change, what would be sent and what the destination has, a page at a time, each page with the whole hold's totals (changes, new, updates, deletes, pages); `approve` and `reject` with a reason, whole, by rule or by record, a group's hold whole, the confirmation and the audit record saying the same totals (#36, #171); the Holds pages show the source's record, what will be sent and what the destination has side by side, by reason, group or record, and decide one, a selection, a group or all after a confirmation, deletes apart (#188) |
| R8.4 | Close a partition by hand, and start a readiness-triggered flow now. | M1 | #37, #177 | Partial: an operator lists and closes periods with fcon readiness (#37); starting a flow now is a run by hand (#87); a page shows what each period waits for (#177), but closes none |
| R8.5 | Test a connection. View and edit a connection's settings; replace or remove a secret. Every change is audited with the old and new value, secrets excepted. | M1 | #105, #87 | Partial: test, view, edit and clear settings, set and replace secrets, audited, on the command line (#105); view, edit and clear settings, set and replace secrets, and Test connection, run by a worker hosting a package that uses it, on the Connections pages (#87); removing a secret not agreed |
| R8.6 | Everything the dashboard can do, the API and the command line can do, under the same rights and the same audit. | M1 | #16, #57, #105, #87, #174 to #177, #188, #209 | Partial: one rights check; the API and command line with tokens for status, runs, retry and check (#57); connections' settings and secrets on the pages and the command line through one service (#105, #87); retry on the pages through `fcon retry`'s service, and Run now, Cancel run and Test connection on the pages under the same rights and audit (#87); holds decided the same way on the pages, the API and the command line (#171, #188); routes, set-aside records, settings, users, tokens and the registry on the pages through the commands' services (#174 to #176), without the API; Run now and Cancel run not yet in the API and command line; deliveries and set-aside records listed, read, retried, skipped, superseded, sent again and dismissed in the API and `fcon deliveries`, through the pages' services, and replayed, reversed and their destination's id corrected there too (#209); a stuck undo tried again or given up on its page, in the API and `fcon deliveries` alike (#202) |
| R8.7 | Budgets, parallel work and connection hours can be changed while running, each with a reason and an optional end time; the difference from the deployed settings is shown. | M2 | — | None |
| R8.8 | A mass action is two steps: a preview that says what it will touch and what budget it is expected to use, then a confirmation that is valid for a short time and only for exactly what was previewed. A selection must be small enough to review. | M2 | — | None |
| R8.9 | The API is described in a standard, machine-readable form. A repeated call with the same key takes effect once. Errors come in one standard shape, and long lists are paged. | M2 | #57 | Partial: one error shape (#57). The machine-readable description, repeat keys and paging moved to M2 (owner, 27-Dec-2026) |
| R8.10 | Every result of an action links to its audit record. | M2 | — | None |
| R8.11 | A slice can be checked against its source: read again and compared with the last read, changing nothing. | M2 | — | None |
| R8.12 | A record or an incoming event set aside can be sent again once its cause is fixed, or dismissed with a reason. | M1 | #36, #202 | Partial: set-aside records sent again or dismissed (#36); one the route has taken since at its version is closed as already delivered, and one sent again that the route sends nothing for is closed, never left retrying (#202); incoming events missing |
| R8.13 | Flows can be run, paused and resumed, and runs cancelled, several at a time, up to a hundred. | M2 | — | None |

### Area 9 — Environments

| ID | Requirement | M | Issues | Status |
|---|---|---|---|---|
| R9.1 | Development, test and production are separate deployments of the same build, each with its own database, connections, secrets and settings. | M1 | #12, #17 | Done |
| R9.2 | In a protected environment every change needs a reason, mass actions need a preview and a confirmation, and actions that can't be undone wait for a second person. New tokens there are read-only unless more is asked for. | M1 | #34, #57, #171, #188 | Partial: reason required for settings, for server commands' changes (#57) and for every decision of a hold (#171); a switch and a hold's decision show what they will do and are confirmed (#173, #188); no second person; a token's role is always chosen, never read-only by default |
| R9.3 | Development and test environments can run on simulated systems. | M1.1 | #131, #132, #133, #124, #243 | Partial: built: the simulator app (#131) with two light, generic systems, ERP 1 and POS 1, and two example templates that run on them (#243), in place of the vendor-shaped systems first built here (#132, #133, #124), which moved to the ready-made repository. Left: the simulator's scenarios that need a browser, not yet run |
| R9.4 | Several test environments can share one machine, each with its own database. | M2 | — | None |
| R9.5 | A test environment can be refreshed from production with personal data masked. | MX | — | None |

### Area 10 — Security

| ID | Requirement | M | Issues | Status |
|---|---|---|---|---|
| R10.1 | Local users and API tokens. An administrator adds users, resets passwords, disables leavers, and makes, lists and revokes tokens. A password set by an administrator works for one sign-in; each user then chooses their own. | M1 | #16, #57, #176 | Done |
| R10.2 | Roles: viewer, operator and administrator, plus two grants: deciding holds, and seeing personal data unmasked. | M1 | #16, #57, #36, #83, #114, #190, #266 | Partial: roles built, with no developer role (#190, ADR 0052, #266); the dashboard's menu shows each role what it may use (#114); the hold-deciding grant used (#36); the unmasking grant unused |
| R10.3 | Secrets are referenced, never shown. They come from environment variables, files, or the database, encrypted with a key kept outside it. They are never logged or sent to a browser. | M1 | #50, #53, #105 | Partial: secrets never shown or logged; connection secrets stored in the database encrypted with a key kept outside it (#105); no file source |
| R10.4 | Every action by a person, an agent or the system leaves a record that can't be changed, and so does every action that was refused. | M1 | #12, #16, #34 | Done |
| R10.5 | Fields marked as personal data are masked on the dashboard, the API and the command line. Unmasking needs the grant and is recorded. | M1.1 | #83, #175, #188 | Partial: on the Data pages personal fields show `****` for everyone (#175); a hold and what a delivery sent show values only with the personal-data right, on the pages, the API and the command line (#171, #188), given on the Users page (#176); a look at them is not recorded, the Data pages have no unmasking, and `fcon data` on the server's machine shows them plain (#83) |
| R10.6 | Webhooks are checked by signature, with protection against replays, a size limit and a rate limit per source. A package declares its webhooks; it does not bring its own receiver. | M1 | #58, #37 | Partial: HMAC-SHA256 signature checked on the server before anything is kept, replays made harmless by the inbox, 1 MiB size limit, declared in code with `fc.Events` (#58); no rate limit per source yet (a question for the owner on #58) |
| R10.7 | The dashboard uses a secure session, a token on every form against forged requests, and a policy that refuses inline scripts. | M1 | #4, #16 | Done |
| R10.8 | Sign-in through an organisation's identity provider. | M2 | — | None |
| R10.9 | Secrets can be read from secret-management services. | M2 | — | None |
| R10.10 | Error text from other systems is cleaned of secrets before it is stored or shown. | M1 | #12, #53, #36 | Partial: package errors and delivery answers cleaned (#36) |
| R10.11 | Tokens can expire, and each is limited to a role. | M1 | #57 | Done |
| R10.12 | Repeated failed sign-ins are slowed, by user and by address. Signing out, or a new password, ends every session of that user. | M1 | #16 | Done |
| R10.13 | There is always an administrator: the last one cannot lose the role. A token never acts above its user: when a user is demoted, disabled or removed, their tokens follow at once. | M1 | #16, #57 | Done: users are only disabled, never removed |
| R10.14 | The key that encrypts stored secrets can be changed; every secret is then sealed again under the new key. | M1 | #129 | Done |
| R10.15 | Building a package warns when a secret is written out in plain instead of being named. | M1 | #52 | Done |
| R10.16 | A person's data can be erased on request from every copy the hub keeps, and from what a destination holds when its route can delete. Fields marked as personal data are encrypted with a key for each person, and erasing destroys that key, so no sealed version is rewritten. Each erasure is recorded without the data, and applied again after a restore. Planned no later than early 2027, ahead of India's data protection duties (owner, 28-Nov-2026). | M2 | — | None: review the date around Feb-2027 (owner, 18-Dec-2026) |

### Area 11 — Alerts and visibility

| ID | Requirement | M | Issues | Status |
|---|---|---|---|---|
| R11.1 | Logs are structured and carry the ids of the flow, run, task, dataset, partition, version and route. | M1 | #4, #12, #45 | Partial: structured logs; not every line carries every id |
| R11.2 | Alert rules: a run failed, a delivery failed, a budget is nearly used up, a hold is waiting, a scheduled start was skipped, a dataset is stale, a dataset has gone quiet, no worker is alive. Rules are set per environment. | M1 | #127 | Planned |
| R11.3 | Alerts go to a webhook, team chat or email. Each channel can be sent a test alert. Alerts are not repeated, a notice that fails to send is tried again, and alerts can be acknowledged and snoozed. | M1 | #127 | Planned: email first (#127); webhook and team chat, acknowledging and snoozing later |
| R11.4 | Health and readiness addresses that an outside monitor can check. | M1 | #4, #12 | Done |
| R11.5 | Metrics and traces can be exported in standard formats. The dashboard works without them. | M2 | — | None |
| R11.6 | Alert rules for a partition that was expected by a time and hasn't arrived, and for volumes far from what is usual. | M2 | — | None |

### Area 12 — Working with AI

| ID | Requirement | M | Issues | Status |
|---|---|---|---|---|
| R12.1 | A new project carries instructions for AI assistants; every command can answer in a form a program can read; an agent can ask what a connector can do. | M1 | #52, #209 | Partial: every command answers one JSON object, a problem included as `error` with what is wrong and what to do, and long lists such as `fcon holds` are paged by key (#209); no AI instructions or connector questions |
| R12.2 | Agent tools that read, and local authoring tools that change nothing, for a read-only token, under the same rights and audit as a person. | M2 | — | None |
| R12.3 | A ready-made procedure for an agent to investigate a failed delivery. | M2 | — | None |
| R12.4 | A fixed set of flow-writing tasks with hidden tests, to measure goal G2. | M2 | — | None |
| R12.5 | Agent tools that act, under the same rights and audit as a person. | M2 | — | None |
| R12.6 | In a protected environment an agent may only ask; what it asks for waits for a person. | M2 | — | None |
| R12.7 | An assistant inside the dashboard. | MX | — | None |
| R12.8 | Data handed to an agent is masked like any other, even when the agent's user may see it unmasked, and marked as untrusted content. Secrets are never handed over. Lists are capped, and each token has its own rate limit. | M1.1 | — | None |
| R12.9 | Agent tools that start a flow or a connector from a template and run it locally, and ready-made procedures for writing a new flow and a new connector. | M2 | — | None |

### Area 13 — Connectors

| ID | Requirement | M | Issues | Status |
|---|---|---|---|---|
| R13.1 | A connector kit: how to read, how to write, what the connector can do, its settings, a self-check and a way to list what it offers. | M1 | #50, #51, #52, #118, #209 | Done: read, write and settings; a package's capabilities and self-check, and the listing of the packages in use (`fcon connectors list`, the Connectors pages) (#118); the helpers a connector uses have a public home, `fcon_sdk.kit`, promised stable, and a check refuses the library's internals in connectors and templates (#209) |
| R13.2 | A connector says what a call and a record cost against a budget, so previews estimate budget use. | M1 | #53, #46 | Partial: a call's cost counted against its budget (#46); no record cost, no previews (R8.8) |
| R13.3 | General-purpose connectors: in-memory, a simulator, a relational database, object storage, web APIs (REST and GraphQL), webhooks, plain HTTP calls, and an embedded analytics database. | M1 | #51, #58, #121, #206, #210, #213 | Partial: in-memory, and a relational database: the Postgres connector reads tables and queries and writes rows by key, by slice or appended, reversible for 30 days (#121); webhooks (#58); web APIs that answer JSON: the HTTP connector reads and writes their records as the flow describes them, one record a write (#210); its stream with `one=` and no `changed=` is read in full, and a record the list lacks is asked for by its `one=` path and deleted only on the API's "not found" (#206); an embedded analytics database: the DuckDB connector does what the Postgres connector does in a DuckDB file or a MotherDuck database, MotherDuck without an automated test (#213). Left, with no issue: GraphQL and plain HTTP calls; object storage moved to M2 (owner, 27-Dec-2026) |
| R13.4 | The simulator can misbehave on purpose: duplicates, late rows, rows deleted for good, keys rewritten, fields added and removed, bursts of events, and refused, failed, slow and dropped calls and a limit reached. | M1 | #51, #131, #144 | Partial: every fault in the simulator app, for every call or a share (#131), the data faults on a read of one entry as on a list (#144); only a few in the test kit (#51) |
| R13.5 | A conformance check that every connector must pass to be called beta or stable. | M1.1 | #51, #28 | Partial: kill and resume checks; no beta or stable gate |
| R13.6 | Connectors install as separate packages. Someone else's connector works without changing the product. | M1 | #118, #64, #68 | Built: a package registers through the `fcon.connectors` entry point and someone else's is bound like a built-in one (#118); a worker builds an installed connector package's environment from the registry and hosts it when switched on (#67, #68) |
| R13.7 | A program installed inside a private network connects out to the server and reads or writes there on its behalf. | M2 | — | None |
| R13.8 | More connectors, as contributors need them: business applications, cloud warehouses, message queues, file transfer, spreadsheets. | M2 | #123, #124, #154, #220, #243 | Partial: the built-in connectors are generic: JSON web APIs (#210), Postgres (#121) and DuckDB, which covers MotherDuck (#213). A connector for one vendor's system is *ready-made*: it lives in a repository of its own and installs like any other package (R13.6, #243); the first two, for an ERP reached through an integration layer and for a point-of-sale app, were built here (#124, #154, #123) and moved there (#243). Left: a post cut off by a worker's crash waiting out its destination's window (#220); other connectors stay M2 |
| R13.9 | The simulator reads from fixture files or generates data from a description with a fixed seed, so runs repeat. Its sinks keep what they received, for tests to check. | M1 | #51, #131 | Partial: the simulator app resets each system to its starting set from a fixture file and runs automatic mode from a fixed seed, and shows what each system was sent (#131); the test kit has a recording destination only (#51) |
| R13.10 | Connectors share one way of calling web APIs, with retries, budget metering and secrets kept out of logs built in. | M1 | #53, #46 | Done: the shared web client retries, keeps secrets out of logs, and takes each call from its task's block of the budget's calls (call-budgets) |
| R13.11 | Every template ships with code, per-environment settings, simulated data, tests and a description. | M1 | #59, #125, #243 | Partial: two example templates on the built-in connectors, each with its code, example settings for the simulated ERP 1 and POS 1 and local databases, simulated data, tests and a README: `erp-materials-to-pos`, the ERP's materials and prices to the POS and into Postgres; and `pos-sales-posting`, the POS's bills posted to the ERP as sales, a large one after approval, and written into Postgres, with a check of the prices charged, and into a DuckDB report (#243). The first template, built here (#125), moved to the ready-made repository (#243). Three generic templates likewise, each with its code, example settings, SQL, simulated data, tests and a README: `table-to-warehouse`, `api-to-warehouse` and `webhook-to-api` (#59). Files to database planned (#253) |
| R13.12 | Connections that sign in with OAuth2 get, refresh and share their tokens across workers, so a system is not asked for a new token by each. | M1 | #88, #159, #210 | Done: a connector package declares `sign_in=OAuth2(...)` (client credentials or refresh token); the worker signs in, keeps one sealed token per tenant, connection and side, renews it under a fenced lease and a budget of 5 calls in 10 minutes, keeps a refresh token the system replaces, hands package code only the access token, reruns a task once when the token is turned down, and stops a side whose sign-in fails, shown on the connection's page (ADR 0044); a package may offer several kinds of sign-in, OAuth2 among them, and the operator chooses one for each side, its token got and shared the same way (#210, ADR 0057); a sign-in secret saved on the page is refused when its side's addresses changed since the form opened (#159) |
| R13.13 | A connector package offers named streams (reads) and operations (writes), each with its fields, key and defaults. A flow uses one by name, overrides only the settings the package allows, and can add its own stream or operation, or build on one, without changing the package. Streams and operations are versioned with their package. | M1 | #118 | Done |
| R13.14 | Every connector package ships, for one system or protocol: its connection settings with secrets marked; what it can do (read modes, how it is safe to repeat, how it deletes, its call limits); its streams and operations with their fields, keys, defaults and the settings a flow may override; a self-check; a simulator or recorded data for tests; the conformance check passing once it exists (R13.5, M1.1); and a description of what it supports, its limits and its support level. It ships no flow, no mapping, no customer's values and no credentials. | M1 | #118, #121, #213, #28 | Partial: the kit declares a package's connection settings, capabilities, streams and operations with their keys, defaults and the options a flow may set, and its self-check (#118); what each package ships is kept by review; the first built-in package, Postgres, ships its connection, capabilities, general streams and operations, self-check and description, tested against a Postgres 18 container in place of a simulator (#121), and DuckDB ships the same, tested against real files (#213); no conformance check (#28) |
| R13.15 | Everything specific to one use stays in the flow: which streams and operations it uses, mappings and transforms, schedules, partitions and slices, the approval policy, values for the settings the package lets it override, and any business rule. A connector holds no business rule. | M1 | #118 | Done: the kit keeps the options a flow may set apart from a connection's settings; the rest is kept by review |
| R13.16 | Built-in connector packages, the generic ones (JSON web APIs, Postgres, DuckDB), live in the product's repository, one distribution each, released together under the product's version (#235). Ready-made connector packages, each for one vendor's system, live in a repository of their own with their simulated systems and templates, and install like any third-party connector (R13.6). A flow package depends on the connector packages it uses at exact versions, through its lock file, like any other library (#64). A connector package depends only on the connector kit: never on the server, the command line, another connector or a flow. A customer package holds the customer's flows and any connector of their own, and installs the way any third-party connector does (R13.6). | M1 | #118, #64, #68, #243 | Built: `packages/connectors/` and `packages/templates/` are workspace members, one distribution each, which the product never imports (#118); a package depending only on the kit is kept by review; a flow package's lock pins them, and the package file carries them to every environment (#65, #67, #68); the ready-made connectors, their simulated systems and their template moved to their own repository, and the product holds only the generic ones (#243) |
| R13.17 | A ready-made connector package, its simulated system or its template names the system it connects to or simulates only to say what it connects to: technical names `fcon-connector-<system>`, shown as "Connector for <System>" in the vendor's own spelling and less prominent than Feather Connect; no vendor logo; no claim of certification, endorsement or partnership; and the vendor's trademark notice in its description. The product names no vendor's system: its built-in connectors are named for what they speak (JSON web APIs, Postgres, DuckDB), and its examples, simulated systems and templates stay generic. | M1 | #118, #243 | Done: the kit shows a package as "Connector for <System>"; the product's simulated systems and templates name no vendor (#243); the rest is kept by review |
| R13.18 | Each template is a package of its own, apart from every connector package and every other template, with its own version and release: technical name `fcon-template-<name>`. A template is a complete flow built on connector packages, the product's built-in ones or a ready-made one. Creating a project from a template (`fcon new --template <name>`) copies it into the customer's package, which then owns it and overrides what it needs; a later version of the template never changes that copy. | M1 | #59, #125, #243 | Done: each template is its own package, found by the entry point `fcon.templates`; `fcon new --template` copies it into the customer's package, named after its folder, with nothing tying it to the template (#125); the product's two are on its built-in connectors (#243) |
| R13.19 | A flow that sends one source to several destinations reads each source dataset once and has one route per destination, each with its own mapping, approval policy and retries. Adding a destination adds a connector package and a route, and changes neither the source's connector nor the other routes. | M1 | #125, #169, #243 | Partial: the template `pos-sales-posting` reads the POS's bills once and sends them through three routes, to the ERP, Postgres and DuckDB, each with its own mapping, and the ERP's with its own approval rule (#243); the first template to show it was built here (#125) and moved to the ready-made repository (#243) |
| R13.20 | Every connection has a read side, a write side, or both, named read and write in every connector, each with its own endpoint and credentials, all secrets sealed, and on the other system its own user with only the rights that side needs (display-only for reads). The connector picks the side for each call; a flow never does, and reads never use the write credentials. With only one side set, a call that needs the other fails before calling anything, with "read not configured" or "write not configured". Where a system offers only one key, the operator may give both sides the same credentials, and the self-check warns that writes are not separated; for sides that sign in with OAuth2, the same client id counts as the same credentials, and two sides never share one refresh token (#88). The self-check tests each side without changing anything. | M1 | #118, #88, #124, #154, #210, #218 | Done: every connector package's connection has a read and a write side, a task is given only its own, a missing side stops the call ("read not configured", "write not configured"), and the self-check tests each side and warns when both share credentials (#118); sides that sign in with OAuth2 count one client id as the same credentials and are refused one refresh token (#88); where the package offers a choice, the operator chooses how each side signs in, apart from the other, and one API key or one user on both sides counts as the same credentials (#210); the first ready-made connector's connection reads through an entry point and a role of its own (#124), and writes through its write entry point, role and user, its test fetching the system's security token and changing nothing (#154), now in the ready-made repository (#243); a package may say its write side signs in with the read side's client unless the operator sets its own, the read side's secret only for the addresses it was entered for, shown on the connection's page with its source and "same client as the read side", each side keeping its own token and the test not warning about it (the first ready-made connector, #218) |
| R13.21 | A simulator app, one package apart from the product (`fcon-simulator`), runs simulated systems side by side under one control plane; each simulated system is a plug-in found through an entry point: the product's own are modules of that package, released with it, and a ready-made connector's comes from a package of its own (owner, 18 and 29-Dec-2026). Each simulated system can be in manual mode (a person adds, changes and deletes entries) or automatic mode (entries are added, changed and deleted at a set interval and mix); its failure scenarios (R13.4) are switched on and off; it shows what it holds, what it was sent and the calls it answered; and it resets to a fixed starting set (R13.9). A connector reaches a simulated system at its address exactly as it reaches the real one, and tests drive the control plane through its API. It never runs in production. | M1.1 | #131, #144, #243 | Partial: built: the app, its kit, its control page with a card per system and its flaky-calls switch, and each system's described calls (#131); the fixes from #142's review: a hub address that can't be used stops the start, a posting kept whole, automatic mode going on with nothing to price, an access token expired only when its scenario goes on, and deleted entries kept only by a system that serves them (#144); two light, generic systems: ERP 1, serving materials and prices as JSON, a page at a time and by what changed, behind OAuth2 client credentials, and taking the sales the POS made; POS 1, taking items and prices and serving bills and bill lines, behind OAuth2 with a refresh token (#243), in place of the vendor-shaped systems of #132, #133, #124 and #154, which moved to the ready-made repository. Left: the control page's scenarios that need a browser, not yet run |

### Area 14 — Tenants

| ID | Requirement | M | Issues | Status |
|---|---|---|---|---|
| R14.1 | Every stored item carries a tenant. An install with one tenant never shows it. Nothing built may assume there is only one. | M1 | #12 | Done |
| R14.2 | Each tenant has its own connections, secrets, budgets, limits, alert channels, users and roles. | MX | — | None |
| R14.3 | Tenants are kept apart by the database as well as by the application, and one tenant can't starve another of workers or budget. | MX | — | None |
| R14.4 | A sandbox tenant is created, and refreshed, from production in one step: it copies the setup, never production's secrets, and its changes are promoted back to production after a preview. | MX | — | None |

### Area 15 — Running it

| ID | Requirement | M | Issues | Status |
|---|---|---|---|---|
| R15.1 | One command starts everything on a laptop with a demo flow, reloads on a change, and opens the dashboard. | M2 | — | None |
| R15.2 | Production runs from a container setup of at most four containers, with no cluster manager required. | M1 | #17 | Done |
| R15.3 | Upgrades change the database forwards only and need no downtime. | M1 | #12, #25 | Partial: forward-only upgrades; not proven with real data |
| R15.4 | Stored data is cleaned up to a retention policy, and its growth is managed. | M1.1 | #126 | Planned: moved from #37 (owner, 18-Dec-2026); trimming the small rows, #117, closed into it |
| R15.5 | Backup, and a restore to a point in time — before a mistake, for instance — that is rehearsed and timed. | M1 | #128 | Partial: the guide and the rehearsed drill (#128); the drill's check of lost versions waits for #222 |
| R15.6 | A documentation site: getting started, concepts, an operating guide, and a reference for every connector, template, command and API, with examples that are tested. | M1.1 | #233 | Partial: <https://feather-tools.github.io/feather-connect/>, published on every merge, with the reference made from the code and the examples run by the tests (ADR 0069); concept pages on approvals and write modes follow builds 5 to 11 of #209 and #202 |
| R15.7 | Releases are versioned by meaning, published as packages and as signed container images with a list of what they contain. | M1 | #25, #235 | Done for M1: a version tag publishes the signed image with its contents list, and the packages (#235, ADR 0062); checking the flow library's public names between releases is #25, signing flow packages is M2 (#69) |
| R15.8 | A contribution guide, a code of conduct, a way to report a security problem privately, and named owners for security-sensitive code. | M1 | #10, #22 | Partial: contribution guide only |
| R15.9 | A deployment chart for a cluster manager. | MX | — | None |
| R15.10 | Each kind of stored data has its own default keeping time, which can be changed: read data until every route has taken it and some days more, delivery history for months, the audit log for years. | M1.1 | #34, #126 | Partial: keeping times per dataset, route and flow, 180 days by default (#37); nothing expires yet (#126) |
| R15.11 | Capacity grows by adding worker processes. A worker asked to stop finishes what it is doing first. | M1 | #45 | Done |
| R15.12 | Written procedures for the common troubles: failed deliveries, a budget used up, database growth, a restore, an upgrade, changing a secret. | M1 | #45, #234 | Done: `docs/runbook.md` § Procedures for the common troubles covers all six (#234) |
| R15.13 | A sizing guide: what volume each deployment size carries. | M2 | — | None |
| R15.15 | The server listens only on its own machine unless told otherwise, and warns when it is. It is reached through a proxy that encrypts traffic. Images hold no secret, and the setup refuses to start without its secret key. | M1 | #4, #16, #17 | Done |
| R15.16 | When the database is missing, out of date or unreachable, or a port is taken, every command says what is wrong and what to do, never a stack trace. | M1 | #4, #12 | Done |
| R15.14 | The one-command local stack runs without a container runtime. | MX | — | None |

## 8. Hard cases

Each must pass before the milestone it belongs to is released.

| ID | Case | Expected | M |
|---|---|---|---|
| HC-01 | A record moves to another slice because a date on it was edited | No stale copy is left where slices are replaced whole | M1 |
| HC-02 | A table with no change stamp | Added, changed and deleted rows are all found | M1 |
| HC-03 | A source rewrites a key in place | The business key keeps exactly one current row | M1 |
| HC-04 | Rows become visible late, inside the look-back | Each is captured once, with no repeat deliveries | M1 |
| HC-05 | Rows are back-dated into a closed period | The scheduled full comparison captures them | M1 |
| HC-06 | A destination is down while its source can be read | The read completes; deliveries catch up afterwards | M1 |
| HC-07 | A high-priority reader and a low-priority writer share one budget | The limit is never exceeded; the reader keeps its share | M1 |
| HC-08 | A daily limit is used up | Work waits for the next window and is shown waiting, not failed | M1 |
| HC-09 | A worker is killed in the middle of a business operation | Nothing is posted twice; it can be reversed on request | M1 |
| HC-10 | A record set aside is overtaken by a newer version of the same key | It is resolved as replaced | M1 |
| HC-11 | A route is added to a live flow | It first receives history, then follows live | M1 |
| HC-12 | A dataset's shape changes | An added field passes; a dropped field waits for a person | M1.1 |
| HC-13 | Two related feeds, headers and lines, arrive on their own | Neither holds the other up; readiness makes only the flows that asked wait | M1 |
| HC-14 | Ten times the normal rate of webhooks | Nothing is lost; delay returns to normal within 5 minutes | M1 |
| HC-15 | New code is deployed while deliveries are in progress | Nothing is lost or delivered twice | M1 |
| HC-16 | The process that starts readiness-triggered flows is killed while starting one | The flow runs exactly once for that period | M1 |
| HC-17 | Data arrives after its period was closed | It is run again once, warned about or ignored, as the flow says | M1 |
| HC-18 | A looked-up dataset gets a new version while a delivery is being applied | That delivery uses one state throughout and records it; the next uses the new one | M1 |
| HC-19 | A record's looked-up row is missing, then added | It is delivered or filtered as the query says; a replay afterwards delivers it complete | M1 |
| HC-20 | A value takes effect on a future date with no change at the source | Nothing before the date; exactly once on the date; nothing new on a repeat | M1 |
| HC-21 | A read is due outside a connection's hours while a webhook arrives | The read waits visibly; the event is stored at once and delivered when hours open | M1.1 |
| HC-22 | A database change stream is interrupted and resumed | No change is lost or applied twice | MX |

## 9. Quality targets

| ID | Target | Checked by | M |
|---|---|---|---|
| Q-01 | Webhook received to destination updated: 30 s or less for 95 in 100 events (aim: 5 s), at 50 events a second | The weekly load run (#283), with one worker | M1 |
| Q-02 | At least 15,000 rows a second per worker from source to spool in M1, and 20,000 in M2 (owner, 30-Nov-2026; #48) | The weekly load run (#283): a first load of a million new records, until its version is sealed. A known miss on some of GitHub's machines (#48) | M1 |
| Q-03 | At least 5 million records a day per environment on the smallest supported deployment: one server and one worker sharing 2 processors and 4 GB, and as much again for Postgres (owner, 1-Jan-2027) | The weekly load run (#283) | M1 |
| Q-04 | No delivery lost or doubled when any process is killed, the database restarts, or the network is slow | The crash tests, and the weekly durability run (#47) | M1 |
| Q-05 | A server restart costs a running task at most one retry. At most 5 minutes of data lost and 1 hour to restore after a failure | The crash tests (#47), restore rehearsal | M1 |
| Q-06 | From a clean install, a demo flow is on the dashboard within 5 minutes | Release checklist | M1 |
| Q-07 | One required database, with no extensions, so a managed one works | Design review | M1 |
| Q-08 | The code that flows are written against is fully typed; test coverage gates are enforced in CI | CI | M1 |
| Q-09 | From the first release, deprecated features keep working for at least two minor releases | Release process | M1 |
| Q-10 | The server meets a recognised application-security standard at its second level; no known critical or high vulnerability at release | Security review, CI scans | M1 |
| Q-11 | An operator recovers a failed delivery in 5 clicks or fewer, with no command line or SQL | Usability test | M1 |
| Q-12 | Container images for the two common processor families. Development works on Windows, macOS and Linux | CI | M1 |
| Q-13 | The dashboard's main pages meet WCAG 2.1 level AA, in light and dark | Automated accessibility checks | M1 |
| Q-14 | Every connector and template has reference documentation and an example that CI runs | Documentation CI | M1 |
| Q-15 | The smallest production deployment runs on one machine, with no paid licence | Design review | M1 |
| Q-16 | A 100-million-row extract completes using the object-storage spool | Performance tests | M2 |
| Q-17 | With several tenants, a request with another tenant's ids is refused on every address and tool | Cross-tenant tests | MX |
| Q-18 | A webhook is acknowledged within 200 ms for 99 in 100 (owner, 1-Jan-2027), whatever its destinations are doing | The weekly load run (#283). A known miss until #148 is fixed | M1 |
| Q-19 | The newest version of a record always wins: an older version never overwrites a newer one, in the hub's data or at a destination, whatever reads, pushes, manual syncs, force pushes, retries or replays run side by side or finish out of order (owner, 25-Dec-2026) | Fault tests, code review. Inside the hub, for events, comparisons and full reads: built and checked by 18 fault tests (#206); syncs by id and force pushes: built, with fault tests (#208); polls side by side: #207 | M1 |

## 10. Limits the product keeps

- **Licence.** MIT. Nothing it ships may depend on code under a licence that would force its terms on users.
- **No cluster manager required.** Everything runs without one.
- **Connections out only from a private network** (R13.7).
- **Seconds, not milliseconds.** "Near real time" means seconds.
- **Drivers that can't be redistributed** are installed by the user, never shipped.

## 11. Decisions to make

Each is settled by the first change that needs it, through that change's ADR step, and recorded
in `adr/`. The walking skeleton (issue #4) settled D-01, D-12 and the first half of D-02, the
storage foundation (issue #12) D-05, the engine's core (issue #43) D-03, and the package
registry (issue #65) D-06; `AGENTS.md` § Project lists the stack and the conventions that follow from them.

| ID | Decision | Needed by |
|---|---|---|
| D-01 | Server framework and how pages are rendered and refreshed | **Settled:** [ADR 0003](../adr/0003-pages-rendered-on-the-server.md) |
| D-02 | The required database, and whether it also holds the spool | The database is **settled:** [ADR 0004](../adr/0004-postgres-18-only.md). The spool: the first change that stores data |
| D-03 | How durable execution is provided: an existing engine behind a small interface of our own, or our own | **Settled:** [ADR 0028](../adr/0028-our-own-engine-on-postgres.md) |
| D-04 | The data model: dataset, record, partition, version, route and ledger for both batches and events. Events are not tied to webhooks: database change events (R3.15, M2) must fit in as one more source of events, resumed from where they stopped, with no redesign | Area 3 |
| D-05 | Environment as deployment, tenant as namespace; how light tenancy is in M1 | **Settled:** [ADR 0009](../adr/0009-tenants-on-every-row.md) |
| D-06 | How flows are packaged, installed and switched without a restart | **Settled:** [ADR 0045](../adr/0045-packages-published-into-a-registry.md) |
| D-07 | How agents reach the product: the protocol, and one service layer under the dashboard, the API and the agent tools | R12.2 |
| D-08 | How it is deployed: the container setup and the one-command local stack | The container setup is **settled:** [ADR 0015](../adr/0015-container-setup.md). The one-command local stack: R15.1 |
| D-09 | How long versions are kept by default, and the archive policy | R3.5 |
| D-10 | The public home: package name, image registry, documentation address | Package names **settled:** [ADR 0008](../adr/0008-fcon-technical-names.md). The registry is **settled:** [ADR 0062](../adr/0062-releases-on-github-one-version.md). The documentation address is **settled:** `https://feather-tools.github.io/feather-connect/` ([ADR 0069](../adr/0069-the-documentation-site-is-built-with-zensical.md)) |
| D-11 | Who maintains it, and how reviews and releases are run | R15.8 |
| D-12 | The lowest supported language version | **Settled:** [ADR 0001](../adr/0001-python-3-14-only.md) |
| D-13 | Whether a transform runs when a route delivers, or its result is stored as a version of its own | Area 4 |
| D-14 | Whether one service layer sits under the dashboard, the API and the agent tools, so rights, previews and audit are the same for all three | Rights **settled:** [ADR 0016](../adr/0016-users-roles-and-one-rights-check.md). Previews and audit follow the same layer: R8.6 |

## 12. Not planned

A visual flow designer; turning the whole dashboard into a single-page application; a hosted
service; an API gateway or developer portal (R3.24's endpoints are declared in flow packages and
reuse the product's rights and budgets; they are not a general gateway with keys, plans and a portal); full business-process management; a marketplace of
connectors; column-level lineage; an optional streaming transport; a visual data-mapping assistant;
finding patterns across many events within a time window (complex event processing): transforms
filter and route record by record, which covers the simple cases.
A piece moves into a milestone only when the owner brings it forward.

## 13. Milestones at a glance

| Milestone | In one line |
|---|---|
| **M1** | The first production release, in four phases: (1) events, webhooks and OAuth2; (2) connector packages, the Postgres connector and the first ready-made connectors and template (moved to their own repository by #243); (3) packaging (publish, install, switch), call budgets, the mass-delete guard, email alerts, a rehearsed restore, changing the secrets key and release hardening; (4) approval rules, the Holds page and side-by-side review |
| **M1.1** | Hardening after the first production release: retention (by June 2027), fault and contract tests, isolation of package hosts, the pages for flows, holds, connections and users, masking personal data, simulated systems, shape changes, connection hours, faster polls and engineering follow-ups |
| **M2** | Good to have: SQL transforms, `fcon query`, the partition grid, bulk actions, backfill preview and two-step mass actions, signing and promoting packages, agent tools and procedures, one-command local start, a sizing guide, the object-storage spool, destinations that confirm later, the data API, erasing a person's data (date reviewed around Feb-2027), sign-in through an identity provider, secret services, the private-network program, metrics export and "expected by" alerts, running-time overrides, comparing environments, AI that acts, and more connectors |
| **MX** | Built only when a real need comes up (was M3): database change events and subscribing to event buses, refreshing a test environment from production, the hub as a middleman between two systems, other systems subscribing to the hub's events, documents passing through, partitioned derived datasets, business calendars, freshness views, the multi-environment page, phone widths, an in-dashboard assistant, full tenancy and the sandbox, a cluster chart, a local stack without containers, and events in the CloudEvents format with versioned shapes, statuses over time and request and reply |

The first release is built one issue at a time, starting with a walking skeleton: the app starts,
answers a health check and shows a sign-in page.
