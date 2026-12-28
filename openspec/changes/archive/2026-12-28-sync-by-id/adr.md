# ADR Review Manifest

- Status: accepted (the owner's merge word, 27-Dec-2026)
- Review date: 2026-12-27

## Review Summary

One new ADR, 0060: a sync by id goes through the inbox, and a force push is a delivery of its own. The
sorting function and the scope (datasets that take events and fetch) need none.

## In-Force ADRs Reviewed

- [0038 The inbox](../../../adr/0038-the-inbox.md): manual events are stored as any event, set-based, unaudited
- [0053 Two reads ordered by tickets](../../../adr/0053-two-reads-ordered-by-tickets.md): a sync's fetch is ordered as any fetch
- [0054 Reads of one slice side by side](../../../adr/0054-reads-of-one-slice-side-by-side.md): one open seal per slice is kept; a queued one is raised to manual
- [0055 Only the source's answer deletes](../../../adr/0055-only-the-sources-answer-deletes.md): a sync deletes only on the fetch's answer
- [0056 What runs first in a flow](../../../adr/0056-what-runs-first-in-a-flow.md): the `manual` trigger, built there, is used here

## New Durable ADRs Created

- [0060 A sync by id goes through the inbox; a force push is a delivery of its own](../../../adr/0060-sync-by-id-through-the-inbox-force-push-a-delivery.md)
