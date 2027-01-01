# 0068. One starting schema, once, and nothing kept for versions never released

- Status: proposed (it needs the owner's acceptance before the pull request merges)
- Date: 2027-01-01
- Decision-makers: the project owner
- Decided in: issue #266; #209, candidates 3 and 6 and part of 4 (the owner, 29-Dec-2026)
- Amends: ADR 0059 (the earlier words for approval rules are no longer read) and ADR 0052 (the developer role
  is gone from the code and the database, no longer read as an operator's)

## Context and Problem Statement

Nothing has been released, and no database has to be kept (the owner, 29-Dec-2026). Yet a new database was made
by 42 migrations, one on top of the other, with columns that nothing uses any more; and the code still read
what only those earlier versions could have written. Production should start without either.

Convention 15 says that a migration that ran is never edited or removed. How do we start clean without
weakening that rule, and when?

## Considered Options

- **One starting schema now.** The builds still to come (#209, #202) add their migrations on top of it.
- **One starting schema after the last of those builds,** just before production.
- **Keep the 42 migrations.**

## Decision Outcome

Chosen option: "one starting schema now". The owner, 01-Jan-2027: "let us complete all instead of waiting. the
build changes can be a migration since it takes some more time to complete it".

1. `20261228T1201Z_starting_schema.sql` makes every table. Its time is just after the last migration it
   replaced, so a new migration always comes after it. One that an open branch
   stamped earlier is given a later time before it merges.
2. `scripts/compare_schemas.py` makes one database from the 42 migrations, read from git, and one from the
   starting schema, and compares them. What differs on purpose is listed there, each with what it became and
   why: the unused columns, the developer role, and what was optional only for rows of earlier versions. CI
   runs it.
3. This is the one exception to convention 15, made once. `scripts/check_migrations.py` lets exactly those 42
   files go, as they were at the commit named there. The starting schema itself is a migration like any other:
   never edited, and each change adds a file after it.
4. `fcon db upgrade` refuses a database made before the starting schema, and says to make it again.
5. The code for versions never released goes: the developer role, the flag that told a host built with an earlier
   flow library apart (`fetches_by_row`), and the words approval rules were written in before ADR 0059.

### Consequences

- Good: a person reads one file to know the database, and production starts from it.
- Good: a column nothing uses, and code nobody can reach, no longer have to be understood or tested.
- Bad: every database made before this, development and trial ones too, is made again, and what it holds is lost.
- Bad: the builds still to come add a few migrations on top, so production starts from the starting schema and
  those, not from one file.
- `scripts/compare_schemas.py`, its CI step and the exception in `scripts/check_migrations.py` have done their
  work once this is merged. They can go with the first release.
