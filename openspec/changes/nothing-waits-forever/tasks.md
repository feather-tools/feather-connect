## 1. Build 7: a delivery goes as soon as the one in front is done (#254)

- [x] 1.1 A deliver task behind an earlier delivery parks, waiting for its predecessor
- [x] 1.2 A delivery's turn ending wakes the slice's first delivery not done
- [x] 1.3 The sweep wakes a parked task that nothing holds up
- [x] 1.4 The #254 crash test passes, its known-fault mark removed

## 2. Build 8 A: a silent database (#256)

- [x] 2.1 A connect time limit and keep-alive checks on every connection
- [x] 2.2 The renewal's own timer gives the task up by the worker's clock and stops its package
- [x] 2.3 The #256 crash test passes

## 3. Build 8 B: a frozen worker waking late (#255)

- [x] 3.1 A package's process dies with its worker, on Linux and Windows
- [x] 3.2 A block's "send within" time, from the claim's lease, checked by the package before the block goes
- [x] 3.3 The #255 crash tests pass

## 4. Build 8 C: a frozen scheduling server (#257)

- [ ] 4.1 Migration: the scheduler's lease and when it last scheduled
- [ ] 4.2 The turn is taken, renewed and taken over by the lease; writes check it
- [ ] 4.3 Nothing scheduled for three minutes is logged as an error and shown on the workers' list
- [ ] 4.4 The #257 crash test passes

## 5. Build 8 D: a database error that never clears (#202 item 1)

- [ ] 5.1 Migration: when a task's database errors began
- [ ] 5.2 Reads, deliveries before their attempt and event seals fail for good past the limit
- [ ] 5.3 `FCON_WORKER_DATABASE_RETRY_FOR`, documented

## 6. Checks

- [ ] 6.1 `docs/runbook.md`, `docs/requirements.md` § 7
- [ ] 6.2 Inner tests of the touched files; the crash and fault tests; static checks; `openspec validate`
