## Why

Feather Connect promises four speeds (`docs/requirements.md` § 9: Q-01, Q-02, Q-03 and Q-18), and nothing
measures them again and again. The first load was measured once, by hand, in November. Sealing one then stopped
finishing for two days, and nobody noticed (#282). Issue 283 asks for a measurement that repeats.

What people get: each week, and before each release, one report says how fast the hub is, beside its targets
and its last runs. A slowdown shows within a week, with the numbers to find it by.

## What Changes

- **A load run**, `scripts/load_run.py`: a first load, a webhook at 50 events a second, a day's records on the smallest
  setup, and the cost of an approval rule on 100,000 records.
- **A weekly workflow**, "Load tests", which also runs by hand. It compares each run with the last ones and fails when
  a number is too slow. It is never part of a pull request or the merge queue.
- **The release checklist** asks for it, beside the durability run.
- **Two targets get the detail they lacked** (owner, 1-Jan-2027): the smallest supported deployment (Q-03) is one
  server and one worker sharing 2 processors and 4 GB, with as much again for Postgres; and a webhook's answer (Q-18) is
  judged at 99 in 100.

Not in this change: making anything faster. Q-01 is measured with one worker, as the standard setup has; with two,
webhooks wait for each other (#148).

## Capabilities

### New Capabilities

None.

### Modified Capabilities

None: no promise to users changes, and nothing in the product does.

## Impact

- `scripts/load_run.py`, `load_hub.py`, `load_report.py`, `.github/workflows/load.yml`; `scripts/durability_hub.py`
  opens the places the load tests' hub differs in.
- `docs/requirements.md`, `docs/runbook.md` (How fast is it), `AGENTS.md` (the release checklist).
- #48 keeps the speed-up, and no longer its first-load measurement. #185 keeps the look-up of the last value sent, and
  the decision on the counting pass; the sealing was fixed by #285, and the measurement is here.
- How we will know it is broken: a run that fails or can't finish is a failed workflow on GitHub. Nothing runs in the
  product, so there is no new log, measure or alert.
