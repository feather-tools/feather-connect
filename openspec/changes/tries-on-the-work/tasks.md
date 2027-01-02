## 1. Build 9 A: a lost seal counts against its events (#258)

- [x] 1.1 Migration: `fcon.inbox_event.worker_crashes`, shown to the manager before the push
- [x] 1.2 Taking back a lost seal's claims counts a crash on each event, and sets aside one at its third
- [x] 1.3 A slice with a crashed event waiting seals one event at a time
- [x] 1.4 The #258 crash test passes, and its known-fault mark goes

## 2. Build 9 B: a deliver task failed by the sweeper fails its delivery

- [x] 2.1 The sweeper's reclaim fails the delivery with its task, saying what to do; an undo stays stuck
- [x] 2.2 The #202 crash test of a delivery whose worker died three times passes, and its mark goes

## 3. Build 9 C: events of a dataset no longer in the code

- [x] 3.1 The sweeper's scan and the seal set them aside, saying the dataset is no longer in the code

## 4. #264: a read behind a stuck read

- [x] 4.1 The worker's read time limit reaches the read task
- [x] 4.2 A wait for a same-way read open longer than twice that limit spends a try, naming it; the last fails

## 5. Build 9 D: a stuck undo tried again or given up (UI route)

- [x] 5.1 The acceptance scenarios of "A stuck undo is tried again or given up", red first
- [x] 5.2 `moves.reverse_again` and `moves.give_up_reverse`: operators and above, a reason, the version read
- [x] 5.3 The page's two forms, shown only for a stuck undo, and the warning line
- [x] 5.4 The API's two routes, and `fcon deliveries undo-again` and `give-up-undo` (R8.6)
- [x] 5.5 The independent verifier against the checklist on #202, at 1280 px; the differences fixed
- [x] 5.6 The review video of the two new scenarios, copied to the Demos folder

## 6. Checks

- [x] 6.1 `docs/runbook.md` entries, `docs/requirements.md` § 7
- [ ] 6.2 Inner tests of the touched files; the crash and fault tests; static checks; `openspec validate`
