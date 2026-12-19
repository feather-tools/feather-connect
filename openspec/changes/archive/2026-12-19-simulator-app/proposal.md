## Why

Flows and connectors are written and tested against systems a developer rarely has: an ERP, a
point-of-sale app, each with call limits, sign-ins and bad days. Today the only stand-ins are the
flow library's in-memory sources and destinations, which a connector never calls over HTTP and
which can't be watched or steered while a test or a demo runs (R9.3, R13.4, R13.9, UC-14).

Issue 131 asks for a simulator app, a package apart from the product, that stands in for outside
systems in development, testing and demos (R13.21). A connector reaches a simulated system at its
address exactly as it reaches the real one; a person watches and steers every simulated system
from one page; tests drive the same controls through an API. This change builds the app and the
shape a simulated system is written in, so the ERP simulator (#132) and the POS
simulator (#133) are each a module of the same package (R13.21, owner 18-Dec-2026) that changes
neither the app nor the other.

What people get:

- **One control page** showing every simulated system side by side, a card each: its address,
  its mode, its failure scenarios, the entries it holds, the entries it was sent, the calls it
  answered and the events it sent, each on a tab, kept current while it is open.
- **Manual mode**, where a person adds, changes and deletes entries with a form, and **automatic
  mode**, where entries are added, changed and deleted at a set interval and mix.
- **Failure scenarios**, each switched on or off, for every call or a share of them: refused,
  failed, slow and dropped calls; a call limit reached; an expired or refused sign-in; and the
  data faults of R13.4 (duplicates, late rows, rows deleted for good, keys rewritten, fields
  added and removed, a burst of events).
- **Flaky calls switched off and on** for a whole system in one step, each scenario keeping its
  setting, and every scenario of a system set at once.
- **Each system's calls described**, on the page and as an OpenAPI document a developer downloads
  for their own tools.
- **Reset** to a fixed starting set and a fixed seed, so a run repeats.
- **Kept across a restart:** what each simulated system holds, was sent and answered, its mode
  and its failure scenarios are kept in a small file on disk, so stopping and starting the
  simulator brings them back (the user, 18-Dec-2026); reset still brings back the starting set.
- **The same controls as a JSON API**, for acceptance and contract tests.
- **ERP 1 and POS 1** (#132, #133) are the systems it ships with and the spec's scenarios use;
  the sample catalogue it first shipped with is gone (the user, 18-Dec-2026).
- It refuses to start with production settings.

Not in this change: pushing events to the hub as webhooks. The kit leaves room for it, and the
ERP simulator (#132) adds it with the webhook format of #58.

## What Changes

- A new uv project, `simulator/`, apart from the product's workspace, lock file and image, with
  the package `fcon-simulator`: the app, its command `fcon-simulator`, the kit a simulated system
  is written with, and each system's description of its calls.
- The acceptance suite gets the simulator's scenarios, started as a process of their own; a run
  can leave the product out (`ACCEPTANCE_PRODUCT=off`) to run only the simulator's scenarios
  without a database.
- CI checks and tests the new project in a job of its own.
- No existing package's code, schema, settings or behaviour changes.

How we will know it is broken: the simulator is a test tool and has nothing to watch in
production, where it never runs. While it runs it logs one line per call it answered, with the
system, the method, the path, the answer and the time taken, and keeps the same calls on its page.

## Capabilities

### New Capabilities

- `simulator`: the simulator app as a developer, a tester or a test meets it: starting it, the
  control page, the simulated system's own address, manual and automatic mode, failure scenarios,
  what it holds, was sent and answered, reset, and the refusal to run in production.

### Modified Capabilities

None.

## Impact

- New: `simulator/` (its `pyproject.toml`, `uv.lock`, `compose.yaml`, README and the package
  `fcon-simulator`); ADR 0040 (the simulator, one package apart from the product, its systems
  modules found by entry point). The simulator keeps its state in a SQLite file of its own; the
  product's database is not touched.
- Touched outside the new project, minimally: `acceptance-tests/` (the simulator's steps and page
  objects, a helper to start it, the switch to leave the product out), `.github/workflows/ci.yml`
  (one job), `docs/requirements.md` § 7 (R9.3, R13.21) and `docs/architecture.md` (one section).
- No migration, no change to the product's dependencies.
