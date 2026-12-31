## 1. Acceptance

- [ ] 1.1 deliveries: version 1's delivery is lost after a restore (the stored records of a version removed, as a partial restore leaves them)

## 2. The check at use

- [ ] 2.1 `versions.whole_or_lost`: count a version's blocks without a lock; on a mismatch lock it, count again, mark it and its deliveries lost with the reason, log a warning, raise `VersionLostError`
- [ ] 2.2 `check_version_blocks` leaves a version already lost as it is, for a mark made again after a rollback
- [ ] 2.3 A lost delivery carries the reason (`operating.mark_lost`)
- [ ] 2.4 The snapshot marks a tail version missing blocks lost (`_check_tail`)
- [ ] 2.5 A delivery of a version's changes checks its version before it starts (`order.start`)
- [ ] 2.6 The worker fails the delivery, then marks the version lost again in a transaction of its own; so do `fcon data record --as-of` and a lookup
- [ ] 2.7 Inner test: a database with a version's blocks removed, then a delivery and a read, and the marks

## 3. Docs

- [ ] 3.1 `docs/runbook.md`: "A version lost", and the restore section's lost versions found at use
- [ ] 3.2 `docs/requirements.md` § 7: R6.9 Done, with #267

## 4. Completion

- [ ] 4.1 Local checks, Codex review, archive
