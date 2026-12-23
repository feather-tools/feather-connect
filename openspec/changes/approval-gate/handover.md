# Handover: the approval gate (#171), 23-Dec-2026

For whoever continues this change on another computer, person or agent. Everything is on the branch
`issue-171-approval-gate`, [PR #172](https://github.com/feather-tools/feather-connect/pull/172) (draft); nothing
is left only on the old computer. Delete this file before the change is archived.

**Work on the branch from one computer at a time**, and pull before you start.

## Start on the new computer

You need git, uv, Docker, the GitHub CLI signed in, and Node for the OpenSpec CLI. On Windows, read AGENTS.md
§ Windows first (Developer Mode, and `core.symlinks` set before the clone).

```
git clone -c core.symlinks=true https://github.com/feather-tools/feather-connect
cd feather-connect
git fetch origin
git worktree add ../feather-connect-issue-171 issue-171-approval-gate
cd ../feather-connect-issue-171
uv sync --all-packages
docker compose up -d --wait
uv run scripts/worktree_env.py 171
uv run fcon users add admin
```

- `.env` is not in git: `worktree_env.py` makes a new one, with its own keys and database. Nothing in the old
  development database is needed.
- Start Docker from this worktree, not from `main`: `compose.yaml` here has `init: true`, without which a slow
  health check restarts Postgres under running tests.
- The approval gate's migration changed while it was built. A database that ran an earlier copy of it is made
  again: `uv run scripts/worktree_env.py 171 --drop`, then without `--drop`.

An agent can start from: "Read `openspec/changes/approval-gate/handover.md`, `design.md` and `tasks.md`, and
continue the change in autopilot mode with the `change-modes` skill."

## Where it stands

- Mode: autopilot. The owner approved the plan on 23-Dec-2026. What is left for the owner: the review videos
  at the end, and the merge.
- Built: tasks 1.1 to 3.11, 3.13 and 3.14. Open: 3.12 and 4.1 to 4.5.
- `main` was merged in at 3525e032. It brought call budgets (#46) and the Packages, Flows and Workers pages (#173).
- **Tests before the merge:** all 59 approval scenarios passed; one of them only when rerun alone, after a command
  timed out.
- **Tests after the merge:** the flow library's 1,714 tests passed, and so did the server's tests of the gate, the
  package host, deliver tasks, budgets and settings, with new ones for a budget reached while the gate reads.
  Ruff is clean. The full server and command-line suites were stopped part-way on the old computer, with a few
  failures not looked at, so they say nothing.
- **Look at this first:** GitHub's full Linux run of the merged code (commit 876b99fa), started 23-Dec-2026 at 13:28 UTC
  and not finished when this was written: https://github.com/feather-tools/feather-connect/actions/runs/51343875338.
  Settle any failure in it before the work below.

## What is left, in order

1. **3.12, the cost.** Measure the counting pass and a large hold on 100,000 records; write the numbers in
   `design.md`. Look first at: a delivery judged whole is shaped twice; the last value sent is asked for once per
   block and reads the answers again; `fcon holds show` has no pages.
2. **Budgets and the gate together** (new with the merge, see below): settle it before the review.
3. **4.2, the docs:** `docs/architecture.md`, `docs/runbook.md`, `docs/server-commands.md` (`fcon holds show`,
   `approve|reject` with `--rule`, `--key`, `--as-shown`, `--reason`), `docs/project-commands.md`,
   `docs/requirements.md` § 7 (R6.7, R6.14, R8.3, R9.2), and AGENTS.md convention 14 (kept changes are written in
   bulk and never audited, ADR 0049). Say plainly that a route with no approval setting now holds a mass delete.
4. **4.1 and 4.4, the checks:** ruff, pyright, vulture, deptry per package, 100% coverage, the dependency audit,
   and every acceptance scenario. GitHub's full Linux run starts only in the merge queue or by hand:
   `gh workflow run ci.yml --ref issue-171-approval-gate`. Its first run on this branch is linked above.
5. **4.3, the reviews:** the `security-baseline` checklist, and a code review by another model than the author.
   At most 3 rounds.
6. **4.5:** the review videos for the owner, then the archive as the last commit. The owner merges.

After the merge, #171 has two more changes: the approval pages, and choosing what waits with a view of what was sent.

## Decided by the owner, beyond the approved plan

All are in `design.md` or the specs:

- Approved changes go in their original order. One whose value changed at the destination since waits again.
- A rule that compares lets a new record go, and a change that doesn't send the rule's field.
- What follows a waiting record or group waits behind it. A group is of one slice: the same department in another
  store goes.
- An approved delete goes while the record is there, whatever its values are now.
- An operator's change to a precondition lapses when a new version of the flow drops that precondition.
- In a flow's own test, approving needs no reason, and deletes stopped by `delete_cap` can't be approved.

## Open points

- **A budget can be too small for the gate.** A block is cut to one call a change, but a destination that is read
  over the web is called for the reading too, and the gate reads every block of a delivery before it sends the
  first. Such a delivery can need more calls than its window has; it then fails, saying it never fits, and a retry
  doesn't help until the limit is raised. No built-in connector reads its destination over the web yet. Cutting
  blocks for both, or keeping what was read across a wait, would settle it.
- **Convention 19** (nothing waits or loops for ever) came with the merge. Check it against a value that changes at the
  destination after every approval: the change then waits for a person again each time, which is visible, not a loop.
- **An older bug, not from this change:** when a route's transform changes a record's key, the in-memory engine
  never sends that record's later delete. The server's code looks right. No issue filed yet.
- **#149 point 3** (a deleted row stays marked) is not changed here; it affects the rules `any new` and `moves`.
- The scenario "A new flow passes its tests at once" failed once while files were being edited, and passed since.
- The server doesn't run the engines' shared contract scenarios yet (#54).

## Running the tests

- One acceptance scenario:
  `uv run --project acceptance-tests python acceptance-tests/run_acceptance.py -i approvals -n "<name>"`.
  On Windows set `PYTHONUTF8=1`.
- On the old Windows computer, more than two test runs at once used up the network ports, and stalls of a minute or
  two failed tests that pass alone. Rerun a failure alone before looking for its cause.
- 25 tests failed on that computer on `main` before this change too: 17 in `test_hosting_*`, two in
  `test_worker_load_check`, and one each in `test_worker_environment_cache`, `test_api_client`,
  `test_publish_command` and the command line's `test_settings`, with two of the Postgres connector's
  `verify-full` tests. Pyright also reports errors on Windows in `hosting/` and `boundary/lockdown.py`, for Linux-only
  calls.
