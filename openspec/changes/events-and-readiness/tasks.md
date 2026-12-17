## 1. First-time setup — `acceptance-tests/` exists; only what this change adds

- [x] 1.1 A scenario project (a page object writing it): a package with the shop's orders pushed as full events and, as a second dataset, as trigger events whose source `fetch`es from a fake "shop system" (a folder the scenario owns: records, down or up, a count of asks per key); order lines and products read in batches; the flows "daily-report" and "hourly-report" waiting with `fc.Ready`; the route "warehouse" from the delivery project; recorded with `fcon catalog record`
- [x] 1.2 Page objects for `fcon data push` (events as JSON lines), `fcon readiness` (list, close), and the support commands a scenario needs that no command makes: running retention with a clock moved past a keeping time, and stopping the server while it fires

## 2. Step definitions — one task per group of pending steps; each = fails for the right reason → implement → passes → commit

- [ ] 2.1 events: an event is kept at once and delivered; delivered while a long read runs (HC-21's event half)
- [ ] 2.2 events: an event sent twice is taken once, its repeat counted
- [ ] 2.3 events: a record's last event counts, by the source's numbers; a retried older event arriving in a later batch never overwrites the newer one kept (owner, 17-Dec-2026)
- [ ] 2.4 events: trigger events fetch once per key; not found is a delete
- [ ] 2.5 events: the source down, events wait and are fetched when it is back; set aside as "fetch failed" after the tries
- [ ] 2.6 events: a burst of 1,000 catches up within 5 minutes (HC-14)
- [x] 2.7 readiness: waits for its datasets; starts once both are in; never holds back a route (HC-13)
- [x] 2.8 readiness: delivered through a route
- [x] 2.9 readiness: split by shop; an operator closes a period, audited (R8.4)
- [x] 2.10 readiness: pushed data ready after a quiet time; waiting while a fetch fails
- [x] 2.11 readiness: exactly once when the server is stopped while firing (HC-16)
- [x] 2.12 readiness: late data runs once more, never a third time; warned; ignored (HC-17)
- [x] 2.13 readiness: a switched-off flow stays waiting; the readiness interval
- [ ] 2.14 stored-data: a row turning up late inside the look-back is delivered once (HC-04)
- [ ] 2.15 stored-data: records expire after every route took them, the version stays expired, its replay refused; kept while a route has not taken it or a set-aside record points to it
- [ ] 2.16 stored-data: old events expire, a waiting one stays; answers expire; task log lines expire

## 3. What no scenario drives — each arrives with the inner test that needs it

- [ ] 3.1 The migration (design § Tables): the inbox and its days, the taken-once table, readiness periods, `task.is_hosted`, `last_read_at` on progress and partitions; the store's table descriptions; `DAILY_TABLES` gains the inbox; readiness checks its days
- [ ] 3.2 The SDK: `fc.Ready` and `fc.Delivered`, refused when wrong (split not a partition field, a schedule beside it, an unknown period); the catalog's `ready` item; the host's `events` and `fetch` reads (batches, a failing batch leaves its keys unanswered); the new settings `keep-events` and `keep-logs`
- [ ] 3.3 Storing events: input checks at the edge (id, key, payload size); taken once under concurrency; the seal task's "not before", moved to now at `SEAL_AT`; a switched-off flow gets no task
- [ ] 3.4 The hosted seal: the claim gives it only to a worker hosting its version; claiming events row by row with expiry; a lost claim rolls the seal back; failed keys' tries and growing waits; set aside after `fetch-tries`; the next task when events remain; a crash mid-fetch cleans up and takes the events again
- [ ] 3.4a A record's newest event kept (`fcon.inbox_key`): one inner test per ordering rule (by number; by own time when neither has a number; mixed or missing never older; equal is older; a later batch; unchanged content still moves the mark; trigger events unaffected)
- [ ] 3.5 The sweeper adds missing seal tasks for waiting events of flows that are on
- [x] 3.6 Readiness rules as plain functions: read through for each change kind, delivered through, split values, closed, quiet, late by read start, the interval; firing in one transaction with the leader's term; a failed or cancelled firing run puts the period back to ready
- [ ] 3.7 Retention: every pin of design decision 9 keeps a day, one test per condition (a delivery not done, keep time not passed, a hold or set-aside record pointing to its records, a pin at or above its commit, the snapshot not covering it) and one where all clear and the day is emptied (owner, 17-Dec-2026); versions moved to expired; `TRUNCATE` under a lock timeout; the grant on days only; `fcon db upgrade` drops empty past days
- [ ] 3.8 Tenants: another tenant's events, periods and days' versions are never read or written by a tenant's work
- [ ] 3.9 Logs: no payload or record content in any line
- [ ] 3.10 Docs: `docs/architecture.md` (events, readiness, retention), `docs/runbook.md` (events piling up, a period stuck waiting, data kept by a stuck route), `docs/requirements.md` § 7 (convention 18), `AGENTS.md` convention 14 if an exception is added

## 4. Completion

- [ ] 4.1 Run the full suite: every scenario passes, zero pending/undefined steps, HTML report generated
- [ ] 4.2 Every end-of-change check of the Python column passes (ruff, format, pyright strict, vulture, deptry per package, pytest with 100% coverage)
- [ ] 4.3 Run `openspec validate events-and-readiness --type change` before archive
