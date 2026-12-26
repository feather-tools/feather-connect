"""What started a task's work, which says when a flow runs it (urgent-work-first; ADR 0055).

Kept on every task (`fcon.task.trigger`). The claim takes a flow's waiting work in the order of
`Trigger`; a place of the flow and of a worker, and a share of the source's calls, are kept for the
`URGENT` ones. Only values: imported by the engine, the budgets and the worker, and imports nothing.
"""

from typing import Literal

# In the order a flow's work is claimed: an operator by hand (a sync by id, a force push), a webhook or
# another event, the scheduled poll, the full comparison.
type Trigger = Literal["manual", "event", "poll", "comparison"]

URGENT: tuple[Trigger, ...] = ("manual", "event")  # work somebody waits for now; the other two are scheduled
