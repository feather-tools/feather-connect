## Context

The owner agreed issue 164's design on 25-Dec-2026, in six points. This document covers its first
pull request in full, and the others only as far as the first must not get in their way.

Today every read of a slice, a poll's, a comparison's or an event seal's, holds the slice's one read
lock (ADR 0024). Reads of a slice so never overlap, and the last one sealed wins. Side by side, that
rule is wrong: a comparison that listed order 1001 at 10:00 and is sealed at 10:50 would write over
the event of 10:20.

```mermaid
flowchart LR
  event["Event: order 1001 changed"] --> inbox[("inbox")]
  inbox -->|event seal: fetch by key| host["package host"]
  plan["Scheduled comparison"] -->|read: list every record| host
  host -->|copies, with the read's tickets| seal["Seal, under the slice's lock:<br/>newer, older or not sure?"]
  seal -->|newer| state[("record state, with its tickets")]
  seal -->|not sure: ask again| inbox
  state --> routes["each route's deliveries, in order"]
```

## Goals / Non-Goals

**Goals:** an exact order of two reads; events beside a comparison of the same slice; a bounded way to
ask again; the fault tests that prove Q-19 inside the hub.

**Non-Goals:** everything listed under "The whole issue" for another pull request.

## Decisions

### 1. Two reads are ordered by tickets, not by a clock (ADR 0052)

A ticket is a number from one database sequence, as a shop's queue machine gives them: a later ticket
always has a higher number, whichever machine asked. A read draws one before it asks the source
(*asked*), committed before the question goes out, and one with each block stored (*answered*).

| Copy A | Copy B | What the hub knows |
|---|---|---|
| asked 10, answered 12 | asked 15, answered 16 | B is newer: it asked after A had its answer |
| asked 10, answered 30 | asked 15, answered 16 | Not sure: A may have seen the record before or after B |

*Rejected:* the database's clock, which ADR 0029 uses for leases. If it is set back five seconds
between two reads, the second looks older and is dropped, and the older copy stays for good. Also
rejected: the source's change time (SAP may give none, or only the day), and tickets per block
instead of per read, which would ask again a little less often for a column on every block.

### 2. The seal compares each copy with the kept one, and has four answers

Under the slice's sealing lock, for each record of the read, and for each present record a comparison
did not list:

| The read, against the kept record's tickets | What happens |
|---|---|
| Same content | Unchanged. The kept tickets move up to the later of the two |
| Asked after the kept answer | The read wins: written, or deleted when it said the record is gone |
| Answered before the kept one was asked | Older: left out, and counted in the log |
| Overlapped, content differs | Not sure: left out, and asked for again (decision 4) |

The same read's own later copy wins over its earlier one, as today; both have the same asked ticket.
A read that found a record unchanged keeps only its key and fingerprint. If the kept record changed
before the seal, there is no copy left to write, so a read that is not older asks again.

**Example.** A comparison asks (ticket 10) and lists order 1001 as "paid". The shop ships it; the
event's fetch asks (15), gets "shipped" (16) and is sealed. The comparison ends (30) and is sealed:
10 to 30 overlaps 15 to 16 and the content differs, so "paid" is left out and the order asked for
again (asked 31). 31 is after 16, so that answer wins, whatever it is.

### 3. A read that changes nothing still settles the record, while another read is open

Take a price that goes 10, 12, then 10 again. The hub holds 10. A long comparison lists 12; meanwhile
a fetch finds 10, "unchanged". If the hub noted nothing, the comparison would look newer than the kept
10 and write 12. So the fetch notes its tickets on the record. The same goes for a record the hub
never held that a fetch found gone: a row marked "not there" keeps the comparison from adding it.

Only a read already under way can bring an older copy, so this is written only while another read of
the dataset is open. A read's lock is taken before it asks (ADR 0053), so the seal can see it.

*Cost:* a comparison that is sealed while an event seal is open writes two numbers on every record it
listed, in place, with no index to change. Expected at a few seconds for a million records; measured
in task 3.9. *Rejected:* one mark per slice instead ("something was sealed at ticket 40"): it costs
nothing to write, but one event during the first load of a million products would make the hub ask for
all of them again.

### 4. Asking again uses the inbox, and is bounded (convention 19)

The seal stores a trigger event for each record it isn't sure of, in its own transaction, unless one
for that record already waits. From there it is an ordinary event: the slice's event seal fetches it
in batches, within the call budget, and it shows as waiting in the inbox.

- **The normal case is one more fetch.** It asks after everything already sealed, so it is newer.
- **It can be unsure again** only if another read of that slice was sealed during that fetch and saw
  other content. That counts as a try, like a fetch that failed: the next waits 30 seconds, then 2
  minutes, 10 minutes and 1 hour.
- **It ends.** Once the dataset's `retry-for` has passed (7 days unless the operator changes it), the
  record is set aside: "it kept changing while it was read: send its event again". Until then
  the kept copy stays: it may be behind, but no older one replaces it.
- **How many:** at most the records other reads settled while the slower read was open.

The hub's own questions are marked as such. One still waiting keeps a readiness period open, as its
data isn't settled; but it doesn't restart the source's quiet time, since the source sent nothing.

*Rejected:* asking in the seal itself (it holds the slice's lock and would wait on the source); a table
of its own, which would need the inbox's claims, tries, budget and page all over again.

### 5. One open read per slice and way (ADR 0053)

`fcon.version` gains `way`: `read`, `comparison` or `fetch`; the unique index on a slice's open version
takes it in. So does the index on a slice's open seal task, by whether it is hosted. Two parts of the
webhooks change go: the plan that came back for buckets whose events were being sealed, and the
comparison's seal that handed waiting events on.

A task's read opens its slice's version before it asks. Today a poll opens it with its first record,
so another seal could not see it.

### 6. No `fetch`, no comparison beside events

A pushed dataset whose source lists but can't fetch has no way to settle "not sure". Its events also
carry the record as the sender had it, at a time the hub can't know. The owner decided that only a
connector with `fetch` combines triggers. So `fcon check` refuses a flow with a schedule over such a
dataset (`comparison-without-fetch`), and a plan on a package published earlier, or given a schedule
by an operator, fails for good with the same words. Its events go on. See Open Questions, 1.

A changes-only read outside a task (`fcon data read`, a developer's command) doesn't know its slices, so
it takes no lock at its start. If another
read of the dataset was sealed since it began, its seal is refused: "the dataset changed since this
read started: read again". So is any record left "not sure" where the source has no `fetch`.

### 7. At a destination nothing changes

Every copy that wins becomes a version with a higher commit number, and a route sends a slice's
versions in that order, one at a time, retries included. An older copy never becomes a version.

**Behind a change that waits for approval.** A route keeps every later change of a waiting record behind
it. It finds them by the record's key and the commit number, in any slice, and never looks at what
brought the change. So the rule holds for each trigger as long as each one reaches the route with a
commit number:

| Trigger | How it reaches the route | Behind a waiting change of the same record |
|---|---|---|
| Poll, comparison, webhook, sync by id, a record asked for again | A new version, with a higher commit | Waits behind it, as today |
| Force push (pull request 5) | No new version: the record hasn't changed. Its delivery takes the dataset's last commit, under the slice's sealing lock | Waits behind it: a change at the same commit or a later one does |

**Example.** Item 1001 waits for approval at 200.00. A webhook brings 120.00: it waits behind. An operator
force pushes 1001: that copy, 120.00, waits behind too. After a rejection the newest one is judged and
sent. A force push made while 200.00 is still the newest sends 200.00 a second time after an approval,
and never around it. The answer to a sync or a force push says "waits behind a change awaiting approval".

*Rejected* for the force push: a delivery sent on its own, beside the route's line. It would pass both
the waiting change and any delivery still on its way.

## The fault tests that prove Q-19

Against a real Postgres, with a source whose answers the test holds back and lets go one at a time:

1. A comparison lists "paid", the event's fetch seals "shipped", the comparison seals: "paid" is in no
   version, and the order is asked for once more.
2. The price that went 10, 12, 10: the comparison's 12 is never sealed over the 10.
3. A comparison lists an order; a fetch finds it gone; it isn't added back.
4. An order made during the comparison, which didn't list it, isn't deleted.
5. A read answered before the kept one was asked, but sealed after it, is dropped with no question.
6. The kept record changes after a read found it unchanged, and before that read is sealed.
7. A record that changes at every fetch waits longer each time and ends set aside; nothing loops.
8. A worker killed after each step (ticket drawn, source answered, block stored, seal under way): the
   work is done again by another, and nothing older gets in.
9. The workers' clocks an hour apart, and one running backwards: the same results. A check of the seal's
   queries shows that none compares a time to order two reads.
10. A thousand random orderings of polls, comparisons, fetches and changes over a few records, from
    printed seeds. After each seal, no record went back to a copy the source had earlier than the kept
    one; once all is quiet, the hub holds what the source has.
11. A change of a record waits for approval on a route. A comparison, an event and a record asked for
   again each bring a later one: none is sent before the decision, and after it the newest goes.

The next pull requests add theirs to the same harness: a slow poll that ends after a sync by id (3 and
5 below), a false mass delete (2), a force push racing a normal send, and test 11 for a poll (3), a
sync by id and a force push (5).

## The whole issue, in eight pull requests

| | Pull request | Needs | Lines, about |
|---|---|---|---|
| 1 | **Newest version wins** (this one): tickets, ask again, events beside a comparison | – | 3,000 |
| 1b | **Postgres fetch by id**: the table and query streams fetch by key, one query a batch | – | 600 |
| 1c | **What runs first**: sync by id, webhooks, polls, comparisons; a place and a share of the call budget kept for the first two | – | 1,800 |
| 2 | **Deletes checked at the source** (R3.34) | 1, 1b | 2,500 |
| 3 | **Several triggers on one dataset** (R3.35): `pushes=` and `compare=`, polls during a comparison, the comparison's schedule | 1, 2 | 4,000 |
| 4 | **Read once, sorted into slices**: for a split by the key's hash or by a field | 2, 3 | 3,000 |
| 5 | **Sync by id, force push, full comparison now** (R5.14): page, command, API | 1c, 3 | 4,500 |
| 6 | **The SAP feed on it**: products and prices polled, compared and pushed; prices read once | 3, 4 | 1,500 |

1, 1b and 1c can run side by side, and so can 4 and 5. Deletes come before the new triggers so that no
new way to delete ever ships without its check (convention 21). The longest chain is 1, 2, 3, 4, 6.

### How the checks of a mass delete stay in the budget and resume (pull request 2)

The comparison checks its own missing records, before it is sealed. When the list ends, the hub works
out which present records it lacked and hands their keys to the same read, in key order, in batches of
`fetch-batch-size`. A record that is there is taken as read; "not there" becomes a delete; an error is
neither.

**Example.** A list comes back without 50,000 of 200,000 products. At 100 a query, Postgres needs 500
queries. A source that takes one call for each, under a budget of 10,000 calls an hour, needs 5 hours.
At the budget's limit the read is parked as any other, with "checked through product 1204" as its
cursor, and goes on from there in the next window. A window that allows not even one batch fails for
good, as today. Checks can also outlast the read's time limit: 50,000 calls of 0.3 seconds take over 4
hours. So a read stopped by its limit goes on from the last record checked, not from the start, and
spends no try when that moved on. Only then is one version sealed, with every confirmed delete in it, so the mass-delete
limit sees their true number and an approver sees only real ones.

*Rejected:* checking through the inbox, 500 at a time: each batch would be a version of its own, and
50,000 deletes would pass the mass-delete limit in hundreds of small pieces.

*The price:* what else that comparison found waits until its checks end. Events and polls don't wait.

### What happens to what exists

| Today | After pull request 1 | After pull request 2 |
|---|---|---|
| Polled, or read whole with `Full()` | Unchanged; its slice is locked from the read's start | Deletes are checked first |
| Pushed, no comparison | Unchanged | Unchanged |
| Pushed and compared, source has `fetch` (SAP) | Events no longer wait for the comparison | Deletes are checked first |
| Pushed and compared, no `fetch` | Its comparison is refused, its events go on | – |
| A custom connector without `fetch`, read with `Full()` | Unchanged: its reads never overlap | New and changed records go on; what is missing is kept, counted and logged; `fcon check` warns, saying how to add `fetch` |

Stored records have no tickets at first. That counts as older than any ticket, so the first read after
the upgrade wins, as today. Nothing has to be read again.

### Beside issue 179 (how a timed-out read spends its tries)

Its working option, not confirmed by the owner yet, is that a time-out spends no try only when it moved
the slice's stored position. Pull request 1 fits it: a comparison has no stored position, so each
time-out spends a try and it ends. Pull request 2 needs one addition: the last record checked counts as
progress too, though it isn't the slice's position. Without that, a long mass delete would use up its
tries and never finish.

## Risks / Trade-offs

- [A source answers from a cache or a lagging copy] → its answer to a new question can be old, and no
  order of questions shows it. Said in the connector guide: `fetch` must read current data.
- [An upgrade with an old worker still running] → until it stops, its seals don't check tickets. The
  steps in `docs/deploy.md` replace the workers right after the upgrade; the note is added there.
- [A comparison's seal gets longer] → decision 3's cost, measured against Q-01 in task 3.9.
- [A seal path without the check] → one function seals (`seal_in`); test 10 runs every way through it.

## Threats (security-baseline)

No new input, address, right or secret. Tickets never leave the database. A key in a record to ask for
again comes from a read already checked at the edge, and the tenant from the task. Log lines give
counts, never a key. A package host can't choose its tickets: the worker draws them.

## Migration Plan

One migration, adding only: the sequence `fcon.read_ticket`; `asked` and `answered`, optional, on
`fcon.version` and `fcon.record_state`; `way`, with a default, on `fcon.version`; `sealed_ticket`,
optional, on `fcon.dataset_progress`. Two unique indexes are replaced by wider ones, as earlier
migrations did: the previous version still runs, as it looks for an open read itself. The upgrade
grants the app user the sequence.

**Undoing it:** put the previous version back. It ignores the new columns, and refuses a second open
read of a slice until the open ones end.

## Open Questions

1. **A package already published that pushes and compares with no `fetch`.** Recommended: its scheduled
   comparison fails, saying what to add, and its events go on. The other choice is to keep today's
   behaviour for it: events wait for the comparison, and a late event can replace a newer listed copy.
   No built-in connector is affected.
2. **For pull request 2: a list that is clearly incomplete.** Check all 50,000 missing records, or stop
   early? Recommended: when more than half of the first 100 checked are still there, fail the comparison
   as incomplete rather than spend 50,000 calls.
3. **For pull request 4: a record that moves to another slice.** A route keeps its order within a
   slice. If a record moves from slice A to B, and A's older delivery is retried after B's was sent,
   nothing in the code found so far stops the older one landing last. It can't happen to a split by the
   key's hash, or to SAP's prices, whose sales area is part of the key. Recommended: prove it with a
   test and close it in pull request 4, before a dataset can be split by a field that changes.
