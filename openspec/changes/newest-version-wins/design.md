## Context

The owner agreed issue 164's design on 25-Dec-2026, in six points, and split it into four parts. This is
the second, issue 206. It is built after 205 (Postgres fetches by key).

Today every read of a slice, a comparison's or an event seal's, holds the slice's one read lock (ADR
0024). Reads of a slice never overlap, and the last one sealed wins. Side by side, that rule is wrong: a
comparison that listed order 1001 at 10:00 and is sealed at 10:50 would write over the event of 10:20.
And sealing a complete read deletes each record the read didn't list, right or wrong.

```mermaid
flowchart LR
  event["Event: order 1001 changed"] --> inbox[("inbox")]
  inbox -->|event seal: fetch by key| host["package host"]
  plan["Full read or comparison"] -->|1. list every record| host
  plan -->|2. fetch each record the list lacked| host
  host -->|blocks, each with its tickets| seal["Seal, under the slice's lock:<br/>newer, older or not sure?"]
  seal -->|newer| state[("record state, with its tickets")]
  seal -->|not sure: ask again| inbox
  state --> routes["each route's deliveries, in order"]
```

## Goals / Non-Goals

**Goals:** an exact order of two reads; events beside a comparison of the same slice; a bounded way to ask
again; no delete without the source's word; the fault tests that prove Q-19 inside the hub.

**Non-Goals:** several triggers declared on one dataset and one read sorted into slices (#207); sync by
id, force push and the SAP feed (#208); what a destination was sent twice (#202).

## Decisions

### 1. Two reads are ordered by tickets, not by a clock (ADR 0053)

A ticket is a number from one database sequence, as a shop's queue machine gives them. A read draws one
before each question to its source (*asked*), committed before the question goes out, and one in the
transaction that stores each block (*answered*). Each block keeps both. A list or a poll is one question; each request to fetch keys is another, however many batches
the host makes of it, as the worker sees none of them before it is asked.

| Copy A | Copy B | What the hub knows |
|---|---|---|
| asked 10, answered 12 | asked 15, answered 16 | B is newer: it asked after A had its answer |
| asked 10, answered 30 | asked 15, answered 16 | Not sure: A may have seen the record before or after B |

*Rejected:* the database's clock. If it is set back five seconds between two reads, the second looks older
and is dropped, and the older copy stays for good. Also the source's change time: SAP may give none.

### 2. The seal compares each copy with the kept one, and has four answers

Under the slice's sealing lock, for each record a block holds and each "gone" a source said:

| The block, against the kept record's tickets | What happens |
|---|---|
| Same content (or gone, and already gone) | Unchanged. The kept tickets move up to the later of each |
| Asked after the kept answer | It wins: written, or deleted |
| Answered before the kept one was asked | Older: left out, and counted in the log |
| Overlapped, content differs | Not sure: left out, and asked for again (decision 4) |

Copies with the same asked ticket answer the same question: the later one wins, as today, also when a long
poll is sealed in parts. A read that found a record unchanged keeps only
its key and fingerprint. If the kept record changed before the seal, there is no copy left to write, so
unless it is older it is asked for again. A record with no tickets was kept before the upgrade: anything
is newer.

**Example.** A comparison asks (ticket 10) and stores order 1001 as "paid" at 30. Meanwhile the shop ships
it; the event's fetch asks (15), gets "shipped" (16) and is sealed. At the comparison's seal, 10 to 30
overlaps 15 to 16 and the content differs, so "paid" is left out and the order asked for again (asked 41).
41 is after 16, so that answer wins, whatever it is.

### 3. Every answer settles its record, whether it changes anything or not

A price goes 10, 12, then 10 again. The hub holds 10. A comparison lists 12; meanwhile a fetch finds 10,
"unchanged". If the hub noted nothing, the comparison would look newer than the kept 10 and write 12.

So for a pushed dataset, scheduled or not, a seal notes the tickets of
every answer it has, always:

- a record found unchanged;
- one the hub can't use, as its shape check or the dataset's transform left it out: the kept copy stays, its tickets
  move up, so an older copy or an older "gone" doesn't get past it;
- one the hub never held that a fetch found gone or unusable: a row marked "not there", shown on no page.

For that, its reads keep the key and fingerprint of all they read. Any other dataset is read in one way only until
#207: its reads never overlap, so it writes what it writes today. Whether a dataset is compared isn't asked: an
operator can clear the schedule while a comparison is open.

*Cost:* a comparison writes two numbers on every record it listed, in place, usually once a night. Expected at a few
seconds for a million records; measured in task 3.12. *Rejected:* writing them only while another read is open. It
saves most of that, but adds a condition that a poll sealed in parts, a resumed read and a crash each have to keep
true (round 1, finding 1). Also one mark per slice: one event during the first load of a million products would make
the hub ask for them all.

### 4. Asking again uses the inbox, and is bounded (convention 19)

An event seal stores no new question: what it isn't sure of is its own event's, which waits for its next try, as one whose
fetch failed. Any other seal stores a trigger event for each record it isn't sure of, in its own transaction, unless an
unclaimed one for that record waits that may be taken now; it only looks for that one, and locks no event. It takes no lock on a
run there either: an event seal locks its run
before the slice, so taking the two the other way round would lock both out. The slice's seal task is
added in the next transaction, and by the sweeper if the worker dies in between.

- **The normal case is one more fetch.** It asks after everything already sealed, so it is newer.
- **It can be unsure again** only if another read of that slice was sealed during that fetch and saw other
  content. That counts as a try, like a fetch that failed: the next waits 30 seconds, then 2 minutes, 10
  minutes and 1 hour.
- **It ends.** Once the dataset's `retry-for` has passed (7 days by default), the record is set aside: "it
  kept changing while it was read: send its event again". Until then the kept copy stays.
- **How many:** at most the records other reads settled while the slower read was open.

A copy the hub isn't sure of is never written. Only a pushed dataset whose definition in force has `fetch` can be asked
again; for any other the copy is left out and counted. That is only a new key that two rows of a table list at once,
which stays the first one's. Else, without `fetch`, no two reads overlap (decision 5).

With `fetch`, a waiting event or question holds back no other of its record: tickets order the answers. Today an event that waits for its next try holds back the later ones of its record; that stays where events carry the record.

The hub's own questions are marked as such, and readiness doesn't count them: the source sent nothing, so they make no
period, hold none open and restart no quiet time. An event that isn't settled is still open, and holds its own period.

*Rejected:* asking in the seal itself, which holds the slice's lock and would wait on the source.

### 5. One open read per slice and way (ADR 0054)

`fcon.version` gains `way`: `read`, `comparison` or `fetch`; the unique index on a slice's open version takes
it in. Where the definition in force has no `fetch`, every read, an event seal's too, is of the way `read`, so they wait for each other, as today. The unique index on a slice's open
seal task takes in whether the task is hosted (an event seal's); every look-up of a slice's next seal
(to hand on events, a wait or a retry, to cancel one for the other, in the sweeper and an operator's retry) names the
kind it means, so an event seal never leaves its events to a comparison's. Two parts of the webhooks change go: the plan that came back for buckets whose events were being sealed, and the comparison's seal
that handed waiting events on. A task's read opens its slice's version before it asks, and holds the slice until its
last seal: one sealed in parts opens the next version in the same transaction. Today a poll opens it with its first
record, so two polls of two flows can overlap. Clean-ups, orphans and waits look only at their own way.

**A slice held by a killed read (202, 2).** A version belongs to a task, or to a command (`fcon data read`). A task's is
freed by what happens to the task. A command's has only its lease, five minutes renewed with each block, and nothing
looks at it today, so a killed command holds its slice for good. Now a read that finds its way taken by a version of no
task, its lease run out, cleans that up and goes on. A read still checking deletes is a task's,
so it is never touched. `resume_read`, which takes over any read by its lease alone and which nothing but tests calls,
is removed. Leases are written from the database's
clock as well as judged by it; today they are written from the worker's. A command that was only slow finds its version gone at its next block or its seal, and stops:
"another read took the slice over: read again".

### 6. No `fetch`, no comparison beside events; with `fetch`, always ask

Without `fetch` nothing can settle "not sure", and the events carry the record as the sender had it, at a
time the hub can't know. So `fcon check` refuses a flow with a schedule over a pushed dataset whose source
lists but can't fetch (`comparison-without-fetch`). A plan of a package published earlier, or given a
schedule by an operator, fails for good with the same words, and its events go on (the owner, 25-Dec-2026).

Whether an event is fetched is decided when it is sealed, by the dataset's definition in force, not by how the event
was stored. With `fetch`, every event only names its record, as it is stored already today; one stored with its record
under an earlier version without `fetch` is fetched all the same, and its copy is never used. An event seal still pinned
to an earlier version without `fetch`, when the one in force has it, takes no event: it ends, and the slice's next seal,
of the version in force, takes them.

**`fetch` is never taken away from a pushed dataset** (the owner, 26-Dec-2026). A switch to a version whose source for a
pushed dataset can't fetch by key, when the dataset's last definition could, is refused: "keep `fetch` in the source,
or put that data in a new dataset". It is a switch-on check, so a switch, a restart and a switch back meet it, and a
connector's new version comes only inside a flow package's; recording refuses it too, for `fcon catalog record` and
going live. Going back: the open question below.

A changes-only read outside a task (`fcon data read`, a developer's command) doesn't know its slices, so it
takes no lock at its start. If another read of the dataset was sealed since it began, its seal is refused:
"the dataset changed since this read started: read again". One so large that it is sealed in parts keeps the parts
sealed before that, and its own parts don't count as another read.

### 7. A complete read asks the source for what it lacked (ADR 0055)

Sealing infers no delete any more. When the list ends, the worker works out the **missing** records: present
in the slice, not among the keys read, and last settled before the list was asked for. One settled since was
read by someone later, so its absence from this list says nothing; the next comparison looks at it.

An empty list is refused before any check, as today, unless the dataset allows one. A record that comes into the hub
from an older read after the list ended isn't noticed as missing; the next full read asks for it.

Then, in the same task, it runs one fetch after another into the same read, 100 keys and then 500 at a time,
exactly as an event seal does: the same frame to the host, budget and checks. A batch that
one whole window of the budget can't finish is asked again at half its size, or at half as many keys as the window has
calls when that is less. The version keeps that size for the checks after it. Each cut counts as progress; sizes only
go down, so it ends: when a single key doesn't fit, the read fails for good, naming the budget, as today. (An event
seal counts on one call a batch, so it can still get stuck there: a fault of today, reported apart.) Each has its own asked ticket, so
its answers are newer than the list and than anything kept before it. Each takes the connection's sign-in anew,
so checks that take hours don't outlive their token.

| The source's answer for a missing record | What happens |
|---|---|
| The record, or one the dataset's transform skips | Stored as read: the list left it out |
| Not there | Stored as a delete, in the read's version; it deletes only a record that is still in that slice |
| An error for now, the time limit | The other batches go on, and the task is tried again for what has no answer. After its last try those records are kept, counted and logged, and the read is sealed without them |
| The package host crashes | The task goes on where it stopped; a third crash fails the read, as today, and nothing of it is kept |
| An error for good, or no word about it | The record is kept and set aside as "fetch failed", as an event's is. Its key is noted as asked, but as no answer came its tickets stay |

**Going on.** When the list ends, the version keeps the list's asked ticket. A version with one isn't cleaned up
when an attempt ends: the next attempt takes it over, as one that waited for its budget is today, and lists
nothing again. What is left to check needs no cursor: the missing records are worked out again, and those already
answered are among the version's stored keys and deletes. A key whose check failed for now is noted in the version as
tried; an attempt checks the keys not yet tried first, and the tried ones only when none is left, so a batch that keeps
failing never stands in front of the rest. Notes spare no try. A try is spent unless the version holds more answers at its end than at its
start, the rule issue 179 set for a stored position. A list cut short is thrown away, so it spends one. Missing records are finite, so it ends. One record
the source always fails on so holds up nothing else: the next full read asks for it again.

Waiting for the budget keeps the version too, a comparison's as well once its list has ended. The end of the list and
a turn that stored an answer or noted a failure count as progress, so the list's calls are never held against the first batch, and the rule that stops a task after three waits without any (`hosting/calls.py`) doesn't
stop a long check.

**An incomplete list.** The keys are checked in the order of their hash, so the first 100 answers are a fair sample of all. They are counted from the stored answers, on taking a read over too, and no fetch goes past 100 before they are
judged: a first fetch of 60 is followed by one of 40. When more than 50 of those 100 are still there, the read fails for good: "the source's list is incomplete:
73 of the first 100 records it left out are still there. Nothing was changed. Check the source, then run it
again." Its version is cleaned up. With fewer than 100 answers there is no such test: each is only believed for its own record.

**Example.** A comparison lacks 50,000 of 200,000 products. At 100 a query Postgres needs 500 queries. A source
that takes one call for each, under a budget of 10,000 calls an hour, needs 5 hours, in five windows. Then one
version is sealed with every confirmed delete in it, so the mass-delete limit sees their true number. What else
that comparison found waits until then; events don't.

**No `fetch`.** The missing records are counted, logged and kept; `fcon check` warns of a polled dataset (`full-read-without-fetch`). A pushed one with a schedule fails the check instead (decision 6), so a flow gets one of the two, never both.
A dataset read from a table of slices fetches through its row's source, which the host must know how to do: the
catalog says so for a package built with this version's library, and one built earlier counts as having no fetch.

**An event that says a record was deleted.** Where the source has `fetch`, events only name a record, so the source is
always asked. Where it has none, an event may carry "deleted": it is the source's own word, and is trusted.

**From a file.** `fcon data read` in full reads a file that is the whole source, so a record it lacks is not there:
the command says the delete itself. The in-memory engine asks the source, as a worker does.

*Rejected:* a new frame between worker and host for the checks: a package's host runs the library it was built
with, and the fetch frame is one every host knows. Also the inbox: ADR 0055.

### 8. At a destination nothing changes

Every copy that wins becomes a version with a higher commit number, and a route sends a slice's versions in
that order, retries included. An older copy never becomes a version.

**Behind a change that waits for approval.** A route finds the later changes of a waiting record by its key and
commit number, in any slice, and never looks at what brought them. So a comparison, an event, a record asked
for again and a checked delete all wait behind it, as today.

**Example.** Item 1001 waits for approval at 200.00. A webhook brings 120.00, then a comparison finds it gone. Both
wait behind; after a rejection the newest, the delete, is judged.

## Where this meets issue 202

The owner moved 202 behind 208, before go-live (25-Dec-2026), so this change is built without it.

- **A read that waits forever for its slice (202, 2)** is fixed here: decision 5.
- **The ledger records pieces, not whether a whole record arrived (202, 10).** This change never sends a record a
  second time at the same commit: one asked for again or found by a check is either unchanged, and makes no version, or
  changed, with a new commit. So it adds no case there. It relies on today's rule that a change is left out when the
  route already holds a newer one, and pins it with a test (15).
- **A database error retried forever (202, 1)** and **events no version takes any more (202, 4)** stay there. The checks
  start through the same path as any read, and the hub's own questions wait as any event does.
- **202's other items** are about switches and lost workers of deliveries. Nothing here changes them.

## The fault tests that prove it

Against a real Postgres, with a source whose answers the test holds back and lets go one at a time:

1. A comparison lists "paid", the event's fetch seals "shipped", the comparison seals: "paid" is in no version, and
   the order is asked for once more.
2. The price that went 10, 12, 10: the comparison's 12 is never sealed over the 10.
3. A comparison lists an order; a fetch finds it gone; it isn't added back, held before or not.
4. An order made during the comparison, which didn't list it, isn't deleted, nor asked for. One found gone by a check,
   then made again and fetched but not usable, isn't deleted by the older answer.
5. A block answered before the kept one was asked, but sealed after it, is dropped with no question.
6. The kept record changes after a read found it unchanged, and before that read is sealed.
7. A record that changes at every fetch waits longer each time and ends set aside.
8. A worker killed after each step (ticket drawn, source answered, block stored, a check stored, seal under way, seal
   done but its task not added): the work is done again by another, and nothing older gets in.
9. The workers' clocks an hour apart, and one running backwards: the same results.
10. A thousand random orderings of comparisons, fetches, checks and changes over a few records, from printed seeds.
    After each seal no record went back to a copy the source had earlier than the kept one; once all is quiet, the hub
    holds what the source has.
11. A change of a record waits for approval. A comparison, an event, a record asked for again and a checked delete each
    bring a later one: none is sent before the decision, and after it the newest goes.
12. An incomplete list, an error, a time-out and a silent source each delete nothing. A first batch that fails for now
    every time, filling each budget window: the keys after it are still checked. One record the source always fails
    on is kept, and the read's other changes and deletes are sealed.
13. A mass delete checked across six budget windows, each smaller than the dataset's fetch batch, by a source that takes a call for each key and one for each batch, a time-out and a killed worker: no key whose answer was stored is
    asked for again, and one version holds every delete. A sample of 100 cut in two, or stored just before a crash, is
    judged as a whole. An access token that expires every few fetches changes nothing.
14. A comparison's seal and an event seal of one slice at the same moment, both ways round: neither locks the other out.
15. A route holds commit 6 of a record; a delivery of commit 5, retried or released later, leaves that record out.
16. A poll sealed in parts, with another read of its slice waiting for the lock: it gets in only after the last part.
17. An event stored with its record under a version without `fetch`, sealed after a switch to one with it: it is fetched.
    A schedule cleared while its comparison is open: the older copy still doesn't win.
18. Without `fetch`: a command's full read and an event seal of one slice at once, both ways round: one waits for the other.
19. The hub's own question makes no readiness period, and fires none.
20. A command killed mid-read: the next read waits out its lease, then goes on. A slow command that lost its slice writes
    nothing more. A read checking deletes, its worker dead, is not taken for one.

Parts 207 and 208 add polls, syncs by id and force pushes to the same harness.

## What happens to what exists

| Today | After this change |
|---|---|
| Polled by a change time | Unchanged; its slice is locked from the read's start |
| Read whole with `Full()`, source has `fetch` | Each delete is checked first |
| Read whole with `Full()`, no `fetch` | New and changed records go on; what is missing is kept, counted and logged; `fcon check` warns |
| Pushed, no comparison | Unchanged |
| Pushed and compared, source has `fetch` (SAP) | Events no longer wait for the comparison; each delete is checked first |
| Pushed and compared, no `fetch` | Its comparison fails, saying what to add; its events go on |

Stored records have no tickets at first, which counts as older than any, so the first read after the upgrade wins,
as today. Nothing has to be read again.

## Risks / Trade-offs

- [A source answers from a cache or a lagging copy] → its answer to a new question can be old, and no order of
  questions shows it. Said in the connector guide: `fetch` must read current data.
- [A worker of the previous version beside this one] → its seals don't check tickets and still infer deletes, so it
  could write an older copy over a newer one. So for this upgrade the workers are stopped first, and started again
  with the new version: work waits in the database for those minutes, the server and the webhooks go on.
  `docs/deploy.md` says so, and an upgrade note repeats it. A read an old worker left finished but not sealed has no
  tickets, so it is "not sure" against anything read since.
- [A comparison's seal gets longer] → decision 3's cost, measured against Q-01 in task 3.12.
- [A seal path without the check] → one function seals (`seal_in`); test 10 runs every way through it.

## Threats (security-baseline)

No new input, address, right or secret. A key to ask for comes from a read already checked at the edge, and the tenant
from the task. A host can't choose its tickets, nor name a delete of a key it wasn't asked about. Log lines give counts,
never a key.

## Migration Plan

One migration, adding only: the sequence `fcon.read_ticket`; `asked` and `answered`, optional, on `fcon.record_block` and
`fcon.record_state`; `way`, with a default, and `list_asked` and `check_batch`, optional, on `fcon.version`; `sealed_ticket`, optional, on
`fcon.dataset_progress`. Two unique indexes are replaced by wider ones, as earlier migrations did: the previous
version's server goes on beside it; its workers are stopped (Risks). The upgrade grants the app user the sequence.

**Undoing it:** stop the workers, cancel the runs that still have an open read, and put the previous version back. It
ignores the new columns, infers deletes again, and has one read of a slice at a time.

## The owner's answers (25-Dec-2026)

1. The plan, tickets, reads side by side, the early stop, and the failing comparison without `fetch`: approved.
2. **An event that itself says a record was deleted:** the source is asked whenever the hub can fetch by key. Where it
   can't, the event is trusted, as the source's own word (decision 7).
3. Issue 202 comes after 208; its item 2 is built here.

## The owner's answers (26-Dec-2026)

After the fifth round the owner agreed to what the review changed: the early stop at more than 50 of the
first 100; a record the source keeps failing on is kept and counted; workers stop briefly for the upgrade;
the extra writing per full comparison of a pushed dataset; and, without `fetch`, a copy the hub isn't sure
of is never written. ADRs 0053, 0054 and 0055 are accepted. One more round by Codex, the sixth and last,
reviews round 5's fixes and how the rules work together.

## The owner's open question: going back to a version without `fetch`

Going back to the version before is how an operator undoes a bad release (package-switch). If that release is the one
that gave a pushed dataset `fetch`, the refusal above leaves the operator on it until a developer publishes a fix that
keeps `fetch`. The choices:

1. **Refuse going back too.** Nothing more to build. The operator switches the flow off and waits for the fix.
2. **Allow it, and set aside every event of that dataset not yet sealed** when the older version goes live: "the
   version on can't fetch it: send it again". One rule, but the sender has to send those events again, and the open
   comparison is cancelled.

## The adversarial review (6 rounds)

| Round | Level 1 | Level 2 | What came of it |
|---|---|---|---|
| 1 | 10 | 2 | Tickets are noted always, not only while another read is open (1, 2). Events are fetched by the definition in force (5, 6). The sample is judged from what is stored (7), the empty list refused first (11), next-seal look-ups name their kind (10), workers stopped for the upgrade (4), an unused take-over removed (9). Said more exactly: tries (8), no lock on events (12). Not changed: a record not noticed as missing waits for the next full read (3), as a list's silence only ever makes the hub ask |
| 2 | 1 | 3 | By Claude Sonnet, as Codex had reached its usage limit. A turn that stored an answer is progress for the budget (1). The early stop needs 50 of 100, so a few missing records never trip it (2). What has no answer after the last try is kept and the rest sealed (3). Every pushed dataset notes tickets, scheduled or not (4). Its four level 3 findings each took a sentence: a "gone" stays in its slice, leases by the database's clock, one ticket for each request, a waiting question holds back no event |
| 3 | 0 | 1 | By Claude Sonnet. A check's batch is cut to what the budget's window can pay for (1). Level 3: a failed check moves no tickets; the hub asks again only with `fetch`, and holds back no event there, which replaces a condition of round 2; a changes-only read keeps the parts it had sealed. Not changed: a record on which the source hangs until the time limit keeps those after it from being checked. They are kept and counted in the log, never lost |
| 4 | 1 | 2 | By Claude Sonnet. Without `fetch`, all reads of a slice take turns, as today, and a copy the hub isn't sure of is never written: round 3 had let the later one win (1, 4). The batch is cut only once it proved too big (2). Readiness doesn't count the hub's own questions (3). A question that waits hours for its next try no longer stands in for a new one (5) |
| 5 | 1 | 1 | By Claude Sonnet. When `fetch` is taken away, a waiting event that only names its record is set aside, never read as a delete, and an event loses the record it carried once its fetch failed (1). A batch that doesn't fit is halved until it does (2). Level 3: a third crash of the host fails the read, as today. The rounds end here, so these fixes had no independent review. The author's own check of them took out a rule that ended older events by the time they were stored, which is a server's clock; and found that the list's calls must not count against the first check |
| 6 | 4 | 2 | By Codex, the last round, on round 5's fixes and how the rules work together. An event's own copy goes once a version with `fetch` is in force, not when its fetch fails: one never tried could outlive a switch to `fetch` and back (1). A check that failed for now is noted as tried, and untried keys go first, so a failing batch can't keep the rest from being checked (2). An event seal's own "not sure" is its own event's try, never a new question (3). A killed command is cleaned up in whichever way holds a read back (4). The budget scenario's source answers each request in one call, so no stored answer is asked twice (5); the early stop counts answers, as the ADR says (6). None changes what the owner accepted |
