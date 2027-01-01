# Datasets, slices and versions

These are the words the dashboard, the command line and the logs use for data. One example runs
through the page: a shop's orders.

## Dataset

A **dataset** is one kind of record read from one source, such as a shop's orders. Its **key** is the
field that names a record, such as `order_id`. A flow reads a dataset once, however many destinations
it goes to.

## Slice

A dataset can be split into **slices**, each kept and delivered by itself, such as each shop's orders. A
problem with one slice doesn't stop the others.

| Split by | For example |
|---|---|
| `fc.Slices`, a table of slices in the flow's code | The orders of each shop, each shop read by itself |
| `fc.ByKeyHash` | A spread of the keys, to share out a large dataset's work |

A dataset with no split has one slice. The library can also split by a day, a month or a value
(`fc.ByDay`, `fc.ByMonth`, `fc.ByValue`), but a hub can't read such a dataset on a schedule yet:
[what it says, and what to do](../../../runbook.md#a-check-refuses-triggers-on-split-or-a-poll-fails-not-built-yet).

## Version

What a read brings is kept as the slice's next **version**. A version is delivered only once it is
**sealed**, and nothing changes it afterwards. A read of everything is sealed at its end, so one that
stops halfway delivers nothing. A long read of what changed is sealed in parts, every 200,000 changed
records, and each part is delivered as it is sealed.

A version keeps only what changed since the hub last saw each record. So:

- reading the same orders again, unchanged, adds no version and sends nothing;
- when one order's amount changed, the next version holds that order alone;
- the dashboard can show what any read brought, and follow one record through them all.

## The newest version wins

A system can answer late, a delivery can be tried again, and two reads can run side by side. Whatever
the order things happen in, an older version of a record never replaces a newer one, in the hub's data
or at a destination.

When two reads disagree about a record, the hub asks the source for that record once more, and that
answer stands. It does so through the source's `fetch`, which gives records by their keys. So `fetch` must
read current data, never a copy that lags:
[A source's `fetch`](../../../../packages/fcon-sdk/README.md#a-sources-fetch).

## Deletes

A read of everything, or a full comparison, can find a record missing. That alone doesn't delete it: the
hub asks the source for the record by its key, and only a clear "not there" makes it a delete. An error,
or no answer, keeps the record. So deletes found this way need a source with `fetch`. Without it, a
missing record is kept.

A read of only what changed never sees that a record is gone, unless the source reports the delete
itself. An event that says a record was deleted is trusted when the source can't be asked.

Next: [how versions reach their destinations](routes.md), and [what starts a read](triggers.md).
