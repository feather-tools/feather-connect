## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [x] 1.1 Page objects: a read that stores a block then stalls (pages/workers.py); a delivery waiting to be sent, and a version whose other flow takes over a route (pages/package_switching.py)

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [x] 2.1 running-work: a read that stalls part of the way every time fails
- [x] 2.2 package-switch: the new version sends a delivery the old flow left waiting; a delivery whose route is gone too is skipped, saying why

## 3. What no scenario drives — each arrives with the inner test that needs it

- [x] 3.1 A read over its time limit spends its try, but for one that sealed part of the way; its last try fails it, saying what to do
- [x] 3.2 Going live settles a dropped flow's unstarted deliver tasks: moved to the route's flow and version, or ended with their deliveries; cut short, failed, reversing, held and being-sent deliveries
- [x] 3.3 A worker ends a delivery whose route left the code while its flow stayed or its task had started

## 4. Completion

- [x] 4.1 The end-of-change checks: ruff, pyright strict, vulture, deptry, the tests of the files touched
- [x] 4.2 Docs: `docs/runbook.md`; `docs/requirements.md` § 7 (R6.15)
- [x] 4.3 The code review (AGENTS.md § Review guidelines), its findings triaged
- [x] 4.4 The new scenarios pass locally, zero pending or undefined steps; the merge queue runs them with the rest
- [x] 4.5 Archive the change as the branch's last commit, after the owner has watched the review videos
