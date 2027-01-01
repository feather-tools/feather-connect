"""Waiting and waking (engine-core design decisions 1 and 3; #42 round 3): a task parked with its reason, then queued again.

A claimed task waits for a predecessor, a connection's hours, a budget or a parent, spending no
try and leaving no attempt row; the transaction that satisfies its condition wakes it. A task
waiting for a budget names it and waits until its full window ends; the budget service
(`fcon_server.budgets.waits`) parks it and wakes the budget's waiters together (call-budgets,
design decision 8). No audit record (ADR 0030).
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from fcon_server.engine import ENGINE
from fcon_server.engine.claims import ClaimedTask
from fcon_server.engine.errors import LeaseLostError
from fcon_server.engine.triggers import URGENT
from fcon_server.store.transaction import Transaction

type WaitingReason = Literal["predecessor", "hours", "budget", "parent"]


@dataclass(frozen=True)
class _Parked:
    """The parked task's id, as the write gives it back."""

    id: UUID


# Fenced by the claim's token, as renew and the endings are. A wait is an ending that got through, so
# it clears when the task's database errors began (#202 group 1 D). The claim count is cleared: it
# counts claims with no recorded end (#42 round 3 fix 4), and a wait is one, so a task that waits
# many times (for a budget, #46) is never failed by the sweeper's reclaim for it.
_WAIT = """
    UPDATE fcon.task
    SET state = 'waiting', waiting_reason = %(reason)s, claim_count = 0, database_failing_since = NULL,
        updated_at = %(now)s, updated_by = %(engine)s, row_version = row_version + 1
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND state = 'claimed' AND claim_token = %(claim_token)s
    RETURNING id
"""

# A wait for a budget, fenced as `_WAIT` is: not before its full window ends, naming the budget.
_WAIT_FOR_BUDGET = """
    UPDATE fcon.task
    SET state = 'waiting', waiting_reason = 'budget', waits_for_budget = %(budget)s,
        not_before = %(until)s, claim_count = 0, database_failing_since = NULL,
        budget_waits_without_progress = CASE
            WHEN %(progressed)s THEN 0
            WHEN budget_waited_until = %(until)s THEN budget_waits_without_progress  -- the same wait, woken early
            ELSE budget_waits_without_progress + 1
        END,
        budget_waited_until = %(until)s,
        budget_cursors_seen = ARRAY(
            SELECT DISTINCT seen FROM unnest(budget_cursors_seen || %(cursors)s::text[]) AS seen ORDER BY seen
        ),
        updated_at = %(now)s, updated_by = %(engine)s, row_version = row_version + 1
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND state = 'claimed' AND claim_token = %(claim_token)s
    RETURNING id
"""

# A queued task given the budget wait of the task that ran in its stead (a seal cancelled for its slice's
# next one), with that task's waits without progress counted on. A task waiting already keeps its wait.
_HAND_BUDGET_WAIT = """
    UPDATE fcon.task
    SET state = 'waiting', waiting_reason = 'budget', waits_for_budget = %(budget)s,
        not_before = %(until)s,
        budget_waits_without_progress = CASE WHEN %(progressed)s THEN 0 ELSE (
            SELECT ran.budget_waits_without_progress
                + CASE WHEN ran.budget_waited_until = %(until)s THEN 0 ELSE 1 END
            FROM fcon.task AS ran
            WHERE ran.tenant_id = %(tenant_id)s AND ran.id = %(from_id)s
        ) END,
        budget_waited_until = %(until)s,
        updated_at = %(now)s, updated_by = %(engine)s, row_version = row_version + 1
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND state = 'queued'
"""

# Only a waiting task is woken, so a wake that comes late, or twice, changes nothing.
_WAKE = """
    UPDATE fcon.task
    SET state = 'queued', waiting_reason = NULL, waits_for_budget = NULL,
        updated_at = %(now)s, updated_by = %(engine)s, row_version = row_version + 1
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND state = 'waiting'
"""


def wait(tx: Transaction, claimed: ClaimedTask, reason: WaitingReason) -> None:
    """Parks the claimed task as waiting for `reason`.

    Spends no try and writes no attempt; clears the claim count, as a recorded end of the claim.
    Raises `LeaseLostError` when the claim's token is no longer the task's.
    """
    params = {
        "id": claimed.id,
        "claim_token": claimed.claim_token,
        "reason": reason,
        "now": tx.now(),
        "engine": ENGINE,
    }
    if tx.fetch_one(_Parked, _WAIT, params) is None:
        raise LeaseLostError


# Every waiter of one budget at once, only those whose window has ended, or only one; each may be claimed at once.
_WAKE_BUDGET = """
    UPDATE fcon.task
    SET state = 'queued', waiting_reason = NULL, waits_for_budget = NULL, not_before = statement_timestamp(),
        updated_at = %(now)s, updated_by = %(engine)s, row_version = row_version + 1
    WHERE tenant_id = %(tenant_id)s AND state = 'waiting' AND waiting_reason = 'budget'
        AND waits_for_budget = %(budget)s AND (NOT %(due_only)s OR not_before <= statement_timestamp())
        AND (%(only)s::uuid IS NULL OR id = %(only)s)
        AND (%(is_urgent)s::boolean IS NULL OR (trigger = ANY(%(urgent)s::text[])) = %(is_urgent)s)
    RETURNING id
"""


def wait_for_budget(  # noqa: PLR0913  # the task, the budget, how long, whether it progressed, and where it was
    tx: Transaction,
    claimed: ClaimedTask,
    budget: str,
    until: datetime,
    *,
    progressed: bool = False,
    cursors: tuple[str, ...] = (),
) -> None:
    """Parks the claimed task as waiting for `budget`, not before `until`, as `wait` parks one.

    Its waits without progress are counted: back to none when it `progressed` since it was
    claimed, else one more, unless it waited until the same end before: woken early by calls given
    back that left too little room, it is the same wait (convention 19). The keys of the `cursors`
    a read's claim was at are kept, for its next claims to know (R5-1). Raises `LeaseLostError` when the claim's token is no
    longer the task's.
    """
    params: dict[str, object] = {"id": claimed.id, "claim_token": claimed.claim_token, "budget": budget}
    params |= {"until": until, "progressed": progressed, "cursors": list(cursors)}
    if tx.fetch_one(_Parked, _WAIT_FOR_BUDGET, params | {"now": tx.now(), "engine": ENGINE}) is None:
        raise LeaseLostError


def hand_budget_wait(  # noqa: PLR0913  # the two tasks, the budget, how long, and whether progress was made
    tx: Transaction, from_id: UUID, task_id: UUID, budget: str, until: datetime, *, progressed: bool
) -> None:
    """Parks the queued task `task_id` waiting for `budget`, not before `until`, in the stead of `from_id`, which waited.

    Its waits without progress go on from `from_id`'s (convention 19). A task not queued is left as it is.
    """
    params: dict[str, object] = {"from_id": from_id, "id": task_id, "budget": budget, "until": until}
    tx.execute(_HAND_BUDGET_WAIT, params | {"progressed": progressed, "now": tx.now(), "engine": ENGINE})


def wake_budget_waiters(
    tx: Transaction, budget: str, *, due_only: bool = False, only: UUID | None = None, is_urgent: bool | None = None
) -> int:
    """Queues every task waiting for `budget`; gives how many.

    With `due_only`, those whose "not before" has passed; with `only`, that one task alone; with
    `is_urgent`, only work started by hand or by an event, or only the other work (ADR 0056).
    """
    params: dict[str, object] = {"budget": budget, "due_only": due_only, "only": only}
    params |= {"is_urgent": is_urgent, "urgent": list(URGENT), "now": tx.now(), "engine": ENGINE}
    return len(tx.fetch_all(_Parked, _WAKE_BUDGET, params))


# Fenced by the row version the sweep read: a task that ran and parked again since is left as it is.
_WAKE_UNCHANGED = """
    UPDATE fcon.task
    SET state = 'queued', waiting_reason = NULL,
        updated_at = %(now)s, updated_by = %(engine)s, row_version = row_version + 1
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND state = 'waiting' AND row_version = %(row_version)s
"""


def wake_unchanged(tx: Transaction, task_id: UUID, row_version: int) -> None:
    """Queues the task `task_id` again if it is still waiting at `row_version`, as a scan found it; else leaves it."""
    tx.execute(_WAKE_UNCHANGED, {"id": task_id, "row_version": row_version, "now": tx.now(), "engine": ENGINE})


def wake(tx: Transaction, task_id: UUID) -> None:
    """Queues the task `task_id` again if it is waiting; a task in any other state is left as it is."""
    tx.execute(_WAKE, {"id": task_id, "now": tx.now(), "engine": ENGINE})
