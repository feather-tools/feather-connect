# 0053. Which of two reads is newer is told by tickets from one database sequence, never by a clock

- Status: accepted (the owner, 26-Dec-2026)
- Date: 2026-12-25
- Decision-makers: the project owner
- Decided in: issue #164, design point 2; built in issue #206

## Context and Problem Statement

A dataset will be polled, pushed to, compared and synced by id at once, so two reads of one record
overlap, and the one that ends last may hold the older copy. The newest version must always win
(Q-19). Workers run on several machines whose clocks differ, and a source may give no change time, or
only the day. The hub needs an order it can trust, and must know when it has none.

## Considered Options

- Tickets: a number from one Postgres sequence, drawn before the source is asked and again once the
  answer is in. A read that asked after another had its answer is newer.
- The database's clock at the same two moments.
- The clocks of the workers.
- The source's own change time, or the order in which reads are sealed.

## Decision Outcome

Chosen option: "tickets", because a sequence only goes up, for every machine, whatever any clock
does. A clock can be set back, by a time correction or a move to a standby server; a read made after
that would look older, and be dropped. In short:

1. A read draws an *asked* ticket and commits it before each question to the source: a list or a poll is
   one question, a request to fetch keys another. It draws the *answered* ticket in the transaction that stores
   a block. Each block keeps both.
2. Each record keeps the tickets of the block that last settled it.
3. In the seal, under the slice's lock, a copy whose read asked after the kept answer wins. One
   answered before the kept one was asked is left out. Any other overlapped: equal content changes
   nothing, and different content is never written, but settled by asking the source for that record again.
4. Every answer settles its record, also one that found it unchanged, unusable, or gone and unknown to the
   hub. A dataset that can only ever be read in one way needs no such note, as its reads never overlap.
5. A time shown to people stays a time. Tickets are never shown and never leave the database.

### Consequences

- Good, because no clock of any machine, the database's included, decides which record is right.
- Good, because "unsure" is a state the hub knows and settles, not a guess.
- Bad, because a list is one long question: a block stored late in it overlaps every read made since
  the list began, so each record they disagree on costs one more call to the source.
- Bad, because a comparison writes two numbers on every record it listed.
- Bad, because it trusts the source to answer with its current data: a source that answers from a
  cache or a lagging copy can still give an old record to a new question.

## More Information

The database's clock (ADR 0029) stays right for leases and expiries, where a step costs a retry, not
a wrong record. The database's own transaction numbers were rejected: they start again when a
database is restored into a new server, and the kept tickets would not.
