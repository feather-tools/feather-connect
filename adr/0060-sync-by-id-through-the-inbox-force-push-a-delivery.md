# 0060. A sync by id goes through the inbox as manual events; a force push is a delivery of its own

- Status: accepted (the owner's merge word, 27-Dec-2026: "merge 208 too once done")
- Date: 2026-12-27
- Decision-makers: the project owner
- Decided in: issue #164, design points 1 and 4; built in issue #208

## Context and Problem Statement

An operator syncs up to 100 records by id and gets an answer for each: changed and sent, no change, or not
found. With a reason, a force push sends unchanged records again, to the routes the operator chose. Each
route's approval rules still apply, and a paused route stays paused. The newest version must still win
against every other read (ADR 0053), and only the source's answer may delete a record (ADR 0055). The hub
already fetches, orders and seals the records an event names. The question is how a sync and a force push
join that path.

## Considered Options

- The ids become manual events in the inbox, and the event seal does the rest. A force push is a delivery
  kind of its own.
- A sync task of its own that fetches and seals, beside the event seal.
- A force push as a replay of the record's version, or as a new version of the unchanged record.

## Decision Outcome

Chosen option: "manual events, and a delivery kind for the force push". In short:

1. A sync is stored as a request: the ids, who asked, and for a force push the reason and the routes. That
   write is audited. Each id is a trigger event in its slice, linked to the request. The slice's seal task
   is `manual`, so it is claimed first, and its manual events are claimed first in the slice.
2. When an event is marked done, it keeps its answer, worked out from the record's state that its seal
   settled: changed, deleted, unchanged or not found.
3. For each event of a force push answered "unchanged", the seal makes a `forced` delivery for each ticked
   route and slice, listing its keys. When it is sent, each key's copy is read from the version that last
   changed it, the newest the hub then holds. It goes through the route's approval rules and order, and the
   guard leaves it out where the route holds a newer commit.

### Consequences

- Good, because one path fetches, orders, seals and deletes, whatever started it, so Q-19 and the check at
  the source hold for a sync without a second proof.
- Good, because a force push reaches only the routes chosen, and only with records the hub holds now.
- Bad, because a sync's answers wait on the flow: when no flow reading the dataset is on, they wait, as a
  webhook's events do.
- Bad, because a webhook seal queued in the slice is raised to manual with the sync.
- Rejected: a sync task of its own, which would be a second pipeline (design point 1). Also a replay of the
  version, which sends all its records, and a new version of an unchanged record, which goes to every route.
