# ADR Review Manifest

- Status: completed
- Review date: 2026-12-25

## Review Summary

Three choices bind every later part of issue 164. The owner approved the first two on 25-Dec-2026; they
become accepted once the adversarial review leaves them standing. The third writes down how the
owner's decision on deletes is built, and is **proposed**.

## In-Force ADRs Reviewed

- 0024 (read and sealing locks): superseded by 0054 once that is accepted. Its sealing lock and its
  commit numbers are kept, and restated there.
- 0013 (concurrency), 0020 and 0022 (sealed versions, bulk rows): kept. Record state gains two columns;
  sealing no longer infers deletes (0055).
- 0029 (the database's clock for expiries): kept; tickets are not an expiry.
- 0030 (engine exceptions): kept; asking again is the engine's own work, with no audit record.
- 0038 (the inbox): kept; a record to ask for again waits there as a trigger event.
- 0049 (changes waiting for approval): kept; what brings a change makes no difference to it.

## New Durable ADRs Created

- [0053](../../../adr/0053-two-reads-ordered-by-tickets.md): two reads ordered by tickets from one
  database sequence.
- [0054](../../../adr/0054-reads-of-one-slice-side-by-side.md): reads of one slice side by side, one of
  each way; supersedes 0024.
- [0055](../../../adr/0055-only-the-sources-answer-deletes.md): only the source's answer deletes.
