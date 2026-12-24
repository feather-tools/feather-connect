# 0049. A change waiting for approval is kept as it would be sent, and the approval sends that copy

- Status: accepted (the owner, 23-Dec-2026)
- Date: 2026-12-23
- Decision-makers: the project owner
- Decided in: issue #171, decisions 2 and 6; amends issue #31 point 9 and AGENTS.md convention 14

## Context and Problem Statement

A record waiting for approval points to its source record, never a copy (issue #31, point 9), so that
masking and retention apply in one place. Approving it reads that record again and runs the route's
transforms again. A lookup or a package version that changed since then changes what is sent, so the
approver approves one thing and the destination gets another. R6.14 requires an approval to send
exactly what the approver was shown.

## Considered Options

- Keep each waiting change as it would be sent, and send that.
- Transform again on approval, and hold again when the result differs.
- Keep the package version and the lookups' commits, and transform again under them.

## Decision Outcome

Chosen option: "keep each waiting change as it would be sent", because it is the only one that sends
what was shown whatever changed since. In short:

1. The changes are kept in `fcon.kept_change_block`, as zstd Parquet blocks written set-based and
   never audited, as the ledger's answers are, so the audit log never holds a record. This is one more
   of convention 14's exceptions. The rows that say what waits, and every decision, are audited.
2. A block is deleted once each of its records is rejected, replaced, or in a delivery that has ended
   for good; an approval alone deletes nothing.
3. A change holding one of the connection's secrets is never kept: it is set aside, saying so.
4. A route's rules and limits come from the flow and are overridden per environment through operator
   settings. A rule the flow marks required can only be made stricter, and the stricter of the two
   applies.
5. A whole delivery that waits is kept the same way, so its hold is made when it is first tried, not
   when its version is sealed.

### Consequences

- Good, because an approver's yes means exactly what they saw.
- Good, because an approval runs no transform again, so nothing they look up can change what is sent.
- Bad, because records are kept in one more place, which masking and retention have to cover.
- Bad, because a hold of a large slice takes about the space of the slice until it is decided.
