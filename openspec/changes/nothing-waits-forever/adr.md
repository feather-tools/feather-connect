## Review Summary

No new ADR. The owner agreed every choice here on issue 202 on 29-Dec-2026 (groups 1 and 3). The
change keeps ADR 0029 (leases by the database's clock) and ADR 0030 (the engine's own moves). The
scheduler's lease replaces the advisory lock with a row the same table already held.
