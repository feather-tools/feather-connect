## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [x] 1.1 A test package whose dataset "orders" (and "returns") reads through the budget "shop-api" from a stub shop API in the suite, a set number of calls per read or per page, with an optional call counted as 20; a route "stock" writing through "shop-api", one call per change; the flow reading "orders" high priority in the code's definitions, the route normal
- [x] 1.2 The stub shop API (support/) records each call with its time, so steps can count calls in all, per second and per change
- [x] 1.3 Page objects for `fcon budgets` (set, clear, list) and for a task's waiting line on the run's page

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [ ] 2.1 call-budgets: "shop-api" allows 100 calls a day (set, listed, audited with its reason)
- [ ] 2.2 call-budgets: a read of 50 calls through a budget with no limits is counted
- [ ] 2.3 call-budgets: two reads on two workers share 20 a day; a limit a second and a limit a day hold together
- [ ] 2.4 call-budgets: the urgent read gets its share while the delivery waits
- [ ] 2.5 call-budgets: a read waits for "shop-api" until 00:00 UTC, spending no try; raising the limit releases it
- [ ] 2.6 call-budgets: a read of 3 pages reads each page once; a delivery that waited sends each stock change once
- [ ] 2.7 call-budgets: a read needing more calls than a day allows waits instead of failing; one call counted as 20 against 10 a second fails at once
- [ ] 2.8 call-budgets: 6 stock changes through 2 calls a second go in 3 blocks, each change once, the delivery's log saying why

## 3. What no scenario drives — each arrives with the inner test that needs it

- [x] 3.1 The SDK: `Route(budget=)` checked as a name and recorded in the catalog; (design 1)
- [x] 3.2 The `call-priority` setting on flows and routes, a route without one taking its flow's (design 4)
- [x] 3.3 The migration (only adds): `fcon.budget`, `fcon.budget_window`, `fcon.task.waits_for_budget` (design 2, 3, 8)
- [x] 3.4 The budget service: limits (set, clear, list with use, audited, protected needs a reason), take a block against every window at once with the reserved share, give back to the same window, the never-fits check, park and wake, the lock order (design 2, 3, 5, 7, 8)
- [x] 3.5 The wire: the task's budget in the read, deliver and event frames; `calls` asks and answers; the web client's block with its lifetime; the wait and never raised as `BaseException`; the host's `waiting` ending (design 6, 7)
- [x] 3.6 The supervisor: answering `calls` for reads, deliveries and event seals, giving back at every end, parking a read with its cursor and read lock, a delivery applying → waiting with its task, event seals handing events back untried (design 6, 8)
- [x] 3.7 The leader's tick wakes due budget waiters (design 8)
- [x] 3.8 `fcon budgets`, its API routes at the operator role, and the waiting line on the run's page and `fcon runs show`
- [x] 3.9 Logs on `fcon.budgets`; docs: `docs/runbook.md` (work waiting on a budget, work refused as never fitting), `docs/architecture.md`, `docs/requirements.md` § 7 (R6.5, R6.12, R13.10, HC-07, HC-08; R13.2's call half), ADR 0048
- [x] 3.10 A batch cut to fit: the smallest allowance, `budgets.batch_limit`, `order.start`'s most block size, the seal's capped claim, the task's log lines (design 9)

## 4. Completion

- [ ] 4.1 Run the full suite: every scenario passes, zero pending/undefined steps, HTML report generated
- [ ] 4.2 Every end-of-change check of the Python column passes (ruff, format, pyright strict, vulture, deptry per package, pytest with 100% coverage)
- [ ] 4.3 The code review (concurrency, crash safety), findings triaged; the PR body lists what was deliberately not handled
- [ ] 4.4 The owner watches the review videos; then sync the specs and archive the change as the branch's last commit
