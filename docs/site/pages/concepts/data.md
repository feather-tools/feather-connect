# Datasets, slices and versions

These are the words the dashboard, the command line and the logs use for data. One example runs
through the page: a shop's orders.

## Dataset

A **dataset** is one kind of record read from one source, such as a shop's orders. Its **key** is the
field that names a record, such as `order_id`. A flow reads a dataset once, however many destinations
it goes to.

## Slice

A dataset can be split into **slices**, each read, kept and delivered by itself: the orders of one
shop, of one day, or of one shop on one day. A problem with one slice doesn't stop the others.

| Split by | For example |
|---|---|
| `fc.ByDay`, `fc.ByMonth` | The orders of 18 October |
| `fc.ByValue` | The orders of shop 12 |
| `fc.ByKeyHash` | A spread of the keys, to share out a large dataset's work |

A dataset with no split has one slice.

## Version

Each read of a slice is kept as its next **version**. A version counts only once the whole read is in:
it is then **sealed**, and nothing changes it afterwards. A read that stops halfway delivers nothing.

A version keeps only what changed since the hub last saw each record. So:

- reading the same orders again, unchanged, adds no version and sends nothing;
- when one order's amount changed, the next version holds that order alone;
- the dashboard can show what any read brought, and follow one record through them all.

## The newest version wins

A system can answer late, a delivery can be tried again, and two reads can run side by side. Whatever
the order things happen in, an older version of a record never replaces a newer one, in the hub's data
or at a destination.

When two reads disagree about a record, the hub asks the source for that record once more, and that
answer stands. This is why a source's `fetch` must read current data, never a copy that lags:
[A source's `fetch`](../../../../packages/fcon-sdk/README.md#a-sources-fetch).

## Deletes

A record missing from a list isn't taken for deleted. The hub asks the source for it by its key, and
only a clear "not there" makes it a delete. An error, or no answer, keeps the record. An event that
itself says a record was deleted is trusted when the source can't be asked.

Next: [how versions reach their destinations](routes.md), and [what starts a read](triggers.md).
