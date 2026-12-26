"""Tasks waiting for a budget: parked until a window frees, woken together (call-budgets, design decision 8).

A claimed task whose block has no room is parked waiting for its budget, spending no try, not
before the end of the first full window; or queued at once when calls given back meanwhile make
room for it. A budget's waiters are woken together, in one statement: when calls given back leave
room for a call at normal priority, when an operator changes its limits, and from the scheduler
leader's tick for those whose window has ended. The claim's fairness and priority then apply as for any
queued task. The engine's own moves: no audit record (ADR 0030).
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from fcon_server.budgets.rules import Length, Priority
from fcon_server.budgets.windows import full_until
from fcon_server.engine.attempts import finish_cancelled
from fcon_server.engine.claims import ClaimedTask
from fcon_server.engine.leases import is_cancel_requested
from fcon_server.engine.triggers import URGENT
from fcon_server.engine.waits import hand_budget_wait, wait_for_budget, wake_budget_waiters
from fcon_server.store.context import Context
from fcon_server.store.errors import StoreError
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.tenant import DEFAULT_TENANT

if TYPE_CHECKING:  # blocks gives back calls through this module's wake
    from fcon_server.budgets.blocks import MustWait

logger = logging.getLogger("fcon.budgets")

WAKER = "system:budgets"  # who the tick's wakes are by


@dataclass(frozen=True)
class _DueBudget:
    """A budget of one tenant with a waiter whose window has ended, as the tick's scan found it."""

    tenant_id: str
    budget: str


type Parked = Literal["waiting", "queued", "cancelled"]


def park(  # noqa: PLR0913  # the task, the wait the take answered, and the block it had no room for
    tx: Transaction,
    claimed: ClaimedTask,
    budget: str,
    until: datetime,
    *,
    window: Length | None = None,
    calls: int = 1,
    priority: Priority = "normal",
    progressed: bool = False,
    cursors: tuple[str, ...] = (),
) -> Parked:
    """Parks the claimed task as waiting for `budget`, not before `until`, the end of its full `window`; gives how it ended.

    The budget's window rows are locked first (the give-back's order: windows, then tasks) and
    looked at again: calls given back since the take answered wait woke nobody, since the task was
    not waiting yet, so when its block of `calls` fits at its `priority` by now, the task is queued
    at once ("queued"). Else it waits ("waiting"). A read or seal asked to cancel ends cancelled
    instead, as it would at a block boundary ("cancelled"); a deliver task's worker never reads
    that flag, so it waits. Spends no try and keeps no claim; counts the wait as one without
    progress unless the task `progressed` since it was claimed (convention 19). Raises `LeaseLostError` when the
    claim is no longer the task's.
    """
    full_ends = full_until(tx, budget, priority, calls, is_urgent=claimed.trigger in URGENT)
    room = full_ends is None
    until = until if full_ends is None else min(until, full_ends)  # a limit changed since the take: the window full now
    if claimed.kind != "deliver" and is_cancel_requested(tx, claimed):
        finish_cancelled(tx, claimed)
        logger.info(
            "tenant %s: %s task %s: cancelled as asked, instead of waiting for budget %s",
            claimed.tenant_id,
            claimed.kind,
            claimed.id,
            budget,
        )
        return "cancelled"
    wait_for_budget(tx, claimed, budget, until, progressed=progressed, cursors=cursors)
    full = "" if window is None else f", its {window} window full"
    logger.info(
        "tenant %s: %s task %s: waiting for budget %s%s, until %s",
        claimed.tenant_id,
        claimed.kind,
        claimed.id,
        budget,
        full,
        f"{until.astimezone(UTC):%Y-%m-%d %H:%M:%S} UTC",
    )
    if not room:
        return "waiting"
    wake_budget_waiters(tx, budget, only=claimed.id)
    logger.info(
        "tenant %s: %s task %s: queued at once, budget %s has room by now",
        claimed.tenant_id,
        claimed.kind,
        claimed.id,
        budget,
    )
    return "queued"


def hand_on(tx: Transaction, claimed: ClaimedTask, next_id: UUID, waited: MustWait) -> None:
    """Hands the claimed task's wait to `next_id`, the queued task that runs in its stead, queued again at once if there is room.

    An event seal told to wait while its slice's next one is queued is cancelled for it (the slice has
    one open event seal); without its wait, the next one would run into the full budget at once, unseen, again
    and again (convention 19).
    """
    full_ends = full_until(tx, waited.budget, waited.priority, waited.calls, is_urgent=claimed.trigger in URGENT)
    until = waited.until if full_ends is None else min(waited.until, full_ends)
    hand_budget_wait(tx, claimed.id, next_id, waited.budget, until, progressed=waited.progressed)
    logger.info(
        "tenant %s: %s task %s: waiting for budget %s until %s, in the stead of task %s",
        claimed.tenant_id,
        claimed.kind,
        next_id,
        waited.budget,
        f"{until.astimezone(UTC):%Y-%m-%d %H:%M:%S} UTC",
        claimed.id,
    )
    if full_ends is None:
        wake_budget_waiters(tx, waited.budget, only=next_id)


def wake(tx: Transaction, budget: str, *, is_urgent: bool | None = None) -> int:
    """Queues every task of the transaction's tenant waiting for `budget`, in one statement; gives how many.

    With `is_urgent`, only those a person or an event started, or only the others (ADR 0056).
    """
    woken = wake_budget_waiters(tx, budget, is_urgent=is_urgent)
    if woken:
        logger.info("tenant %s: budget %s: %d waiting tasks woken", tx.tenant_id, budget, woken)
    return woken


def wake_due(store: Store) -> int:
    """Wakes, for every tenant, each task waiting for a budget whose "not before" has passed; gives how many.

    The scheduler leader's tick calls it. The scan reads across tenants as the sweeper's do (ADR
    0030); each budget's wake runs in a transaction of the tenant the scan found it in, rechecks
    each task as still due. A budget whose wake fails is logged and left to the next tick, and the
    others are still woken, as the sweeper does with its rows.
    """
    scanner = Context(tenant_id=DEFAULT_TENANT, actor=WAKER, request_id=f"budgets-{new_id()}")
    with store.transaction(scanner) as tx:
        due = tx.fetch_across_tenants(_DueBudget, "due_budget_waits")
    woken = 0
    for found in due:
        try:
            with store.transaction(Context(found.tenant_id, WAKER, scanner.request_id)) as tx:
                count = wake_budget_waiters(tx, found.budget, due_only=True)
        except StoreError as err:
            logger.warning(
                "tenant %s: budget %s: waiting tasks not woken, tried again next time: %s: %s",
                found.tenant_id,
                found.budget,
                type(err).__name__,
                err,
            )
            continue
        logger.info(
            "tenant %s: budget %s: %d waiting tasks woken, their window ended", found.tenant_id, found.budget, count
        )
        woken += count
    return woken
