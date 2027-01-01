# Triggers

A **trigger** is what tells the hub to look for changes in a dataset.

| Trigger | What happens | Good for |
|---|---|---|
| **Poll** | On a schedule, the hub asks the source what changed since last time | Most sources |
| **Webhook** | The source calls the hub when a record changes | Changes needed within seconds |
| **Full comparison** | On a schedule of its own, the hub goes through every record of the source | Catching what the other two missed, deletes included |

One dataset can have all three, when it has no split or is split by `fc.ByKeyHash`. Whichever finds a change, the hub asks the source for the record as it
is now and keeps it once, so each route gets the change once and
[the newest version wins](data.md#the-newest-version-wins).

```python
--8<-- "docs/examples/several_triggers.py:dataset"
```

A webhook beside a poll only names the record that changed, so the source must be able to give one record
by its key. For a comparison, it must also be able to list every record. `fcon check` says when it can't,
and what to add. A dataset fed by webhooks alone, `change=fc.Events(...)`, can also take the whole record
from the event.

An operator can change a schedule on the dashboard without a new version of the flow, and clear it
back to the code's.

## By hand

When the source can give a record by its key, an operator can also bring records of a dataset with a
webhook or a comparison over now, by their ids, or send a record again that hasn't changed. Both are on
the dataset's page of the dashboard and in the `fcon datasets refresh` command.

## Waiting until the data is complete

A flow can wait until the data it needs is complete for a period, such as a day, and is then started
once for it. This is **readiness**.
