"""Blocks of calls taken against a budget and given back (call-budgets, design decisions 3, 5 and 7; ADR 0048).

The supervisor takes a block when its task's host asks for calls, and gives the unused calls back
when the task ends, waits or asks again. A take checks and counts every window at once, in one
short transaction of its own: the day's window always, the others while they are limited. Every
length has a row, made the first time, so the rows held never grow mid-take; they are locked in
the order tenant, budget, length before the limits are read, so two takes never deadlock and a
take sees a change to the limits that it waited for. A row whose window has passed is counted
afresh. The window rows are written here alone, stamped `system:budgets`,
without an audit record. Times are the database's clock's (ADR 0029).
"""

import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from fcon_server.budgets.rules import (
    PARKED_LENGTHS,
    Length,
    Limits,
    Priority,
    Used,
    block_lasts_s,
    block_size,
    calls_per,
    counted_lengths,
    full_windows,
    longest_allowance,
    never_fits,
    room_left,
)
from fcon_server.budgets.waits import wake
from fcon_server.budgets.windows import BUDGETS, Window, has_room, hold, made_and_held, read_limits
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store, Transaction

logger = logging.getLogger("fcon.budgets")


@dataclass(frozen=True)
class Block:
    """Calls granted to one task at a time: how many, each window's start they were counted in, and their lifetime.

    `is_urgent` says whose calls they were counted as (ADR 0055). `ends_at` is by the database's clock; `lasts_s` is how long from the take, for a host that
    counts on its own steady clock.
    """

    budget: str
    calls: int
    windows: tuple[tuple[Length, datetime], ...]
    ends_at: datetime
    lasts_s: float
    is_urgent: bool = False


@dataclass(frozen=True)
class Granted:
    """A take that got its whole block."""

    block: Block


@dataclass(frozen=True)
class MustWait:
    """A take with no room: wait until `until`, the end of the first full window, `window`.

    `calls` and `priority` are the asking call's cost it had no room for, so the park looks again for
    room for that call (a take then grants what is left, adversarial round 2).
    `most_calls` is the calls the longest limited window the work would be parked for allows at that
    priority, in `most_window`, which started at `most_window_start`: work that has spent more than
    that since its last progress, all in this one window, could never finish, however its calls
    spread over shorter windows. A window no longer than `SHORT_WAIT_S` is waited in place, not
    parked, so it is not counted.
    """

    budget: str
    until: datetime
    window: Length = "day"
    calls: int = 1
    priority: Priority = "normal"
    most_calls: int | None = None
    most_window: Length | None = None
    waits_s: float = math.inf  # how long from the take until `until`, by the database's clock
    progressed: bool = False  # whether the task made progress since it was claimed, which the supervisor knows
    most_window_start: datetime | None = None
    cursors: tuple[str, ...] = ()  # the keys of the cursors a read's claim was at, for its next claims to know

    def never_finishes(self, spent: int, cost: int, spent_from: Mapping[Length, datetime]) -> str | None:
        """Why work that spent `spent` calls since its last progress, and asks for a call of `cost`, never finishes; else None.

        `spent_from` is the windows the first of those calls was counted in. Waiting would replay
        them in the next window and stop at the same point, for ever (convention 19), when they
        were all spent in the longest window's current one; spread over two, they may fit after a
        wait, and the task's waits without progress stop them if not (adversarial round 5). The
        reason says what to do.
        """
        if self.most_calls is None or self.most_window is None or spent + cost <= self.most_calls:
            return None
        if spent_from.get(self.most_window) != self.most_window_start:
            return None
        return (
            f"never fits budget {self.budget} ({calls_per(self.most_calls, self.most_window)}): "
            "raise the limit or retry"
        )


@dataclass(frozen=True)
class NeverFits:
    """A call or a read that no window could ever hold at its priority, and why, naming the budget."""

    budget: str
    reason: str


# The block counted in the windows the take checked: a row of a window that has passed starts afresh;
# a start is never moved back.
_COUNT = """
    UPDATE fcon.budget_window AS window_
    SET used = CASE WHEN window_.window_start < counted.start THEN 0 ELSE window_.used END + %(calls)s,
        used_urgent = CASE WHEN window_.window_start < counted.start THEN 0 ELSE window_.used_urgent END
            + %(urgent_calls)s,
        window_start = greatest(window_.window_start, counted.start),
        updated_at = %(now)s, updated_by = %(by)s, row_version = window_.row_version + 1
    FROM unnest(%(lengths)s::text[], %(starts)s::timestamptz[]) AS counted (length, start)
    WHERE window_.tenant_id = %(tenant_id)s AND window_.budget = %(budget)s AND window_.length = counted.length
"""

# Only from a window whose start is still the block's: a window that has moved on keeps its count.
_GIVE_BACK = """
    UPDATE fcon.budget_window AS window_
    SET used = greatest(window_.used - %(unused)s, 0),
        used_urgent = greatest(window_.used_urgent - %(unused_urgent)s, 0),
        updated_at = %(now)s, updated_by = %(by)s, row_version = window_.row_version + 1
    FROM unnest(%(lengths)s::text[], %(starts)s::timestamptz[]) AS counted (length, start)
    WHERE window_.tenant_id = %(tenant_id)s AND window_.budget = %(budget)s AND window_.length = counted.length
        AND window_.window_start = counted.start
"""


def _context(tenant_id: str) -> Context:
    """The budget service's context in the tenant `tenant_id`, which the claimed task gave."""
    return Context(tenant_id=tenant_id, actor=BUDGETS, request_id=f"budgets-{new_id()}")


def _must_wait(  # noqa: PLR0913  # the budget, its limits and windows, which are full, and the block asked for
    budget: str,
    limits: Limits,
    windows: list[Window],
    full: tuple[Length, ...],
    *,
    calls: int,
    priority: Priority,
) -> MustWait:
    """The wait until the first of the full windows ends, for room for `calls` at `priority`, with the most a window allows."""
    first = min((window for window in windows if window.length in full), key=lambda window: window.ends_at)
    most = longest_allowance(limits, priority, PARKED_LENGTHS)
    most_calls, most_window = (None, None) if most is None else most
    waits_s = (first.ends_at - first.now).total_seconds()
    most_start = next((window.start for window in windows if window.length == most_window), None)
    return MustWait(
        budget,
        first.ends_at,
        first.length,
        calls,
        priority,
        most_calls,
        most_window,
        waits_s,
        most_window_start=most_start,
    )


def _count(tx: Transaction, budget: str, windows: list[Window], *, calls: int, is_urgent: bool) -> Block:
    """Counts `calls` in each window, as urgent work's or not, and gives the block, lasting until the shortest window ends (normal: 10 s at most)."""
    tx.execute(
        _COUNT,
        {
            "budget": budget,
            "calls": calls,
            "urgent_calls": calls if is_urgent else 0,
            "lengths": [window.length for window in windows],
            "starts": [window.start for window in windows],
            "now": tx.now(),
            "by": BUDGETS,
        },
    )
    now = windows[0].now
    to_shortest_end_s = (min(window.ends_at for window in windows) - now).total_seconds()
    lasts_s = block_lasts_s(to_shortest_end_s=to_shortest_end_s)
    started: tuple[tuple[Length, datetime], ...] = tuple((window.length, window.start) for window in windows)
    return Block(budget, calls, started, now + timedelta(seconds=lasts_s), lasts_s, is_urgent)


def take(  # noqa: PLR0913  # the store, whose budget, its priority and sort, and the two numbers the host asked with
    store: Store,
    tenant_id: str,
    budget: str,
    priority: Priority,
    want: int,
    cost: int,
    *,
    is_urgent: bool = False,
) -> Granted | MustWait | NeverFits:
    """Takes a block of calls of the tenant's `budget` for work of `priority`, in one short transaction.

    `is_urgent` when a person or an event started the work, whose calls are counted apart (ADR 0055).
    `want` is the calls the host asked for, `cost` what its next call counts as. Gives the whole
    block, counted in every window, or only what is left when that still pays for the call (so a
    batch that fits its window can finish); or, when a window has no room for it, the wait until the
    first full window ends, counting nothing; or, when the call is over a limit at this priority,
    that it never fits. Raises `ValueError` for a `want` or `cost` below one.
    """
    if want < 1 or cost < 1:
        raise ValueError(f"a take asks for at least one call, counted as at least one: want {want}, cost {cost}")
    with store.transaction(_context(tenant_id)) as tx:
        held = made_and_held(tx, budget)  # before the limits, so a change to them that this waited for is seen
        limits = read_limits(tx, budget)
        reason = never_fits(limits, budget, priority, cost=cost)
        if reason is not None:
            logger.warning("tenant %s: budget %s: a call never fits: %s", tenant_id, budget, reason)
            return NeverFits(budget, reason)
        counted = counted_lengths(limits)
        windows = [window for window in held if window.length in counted]
        calls = block_size(limits, want=want, cost=cost)
        used: dict[Length, Used] = {window.length: window.used_now(is_urgent=is_urgent) for window in windows}
        full = full_windows(limits, priority, used, calls=calls)
        room = room_left(limits, priority, used)
        if full and room is not None and cost <= room < calls:  # the call fits: what is left, not a whole block
            calls, full = room, ()
        if full:  # no room even for the call: wait for room for it, as a take then grants what is left
            full = full_windows(limits, priority, used, calls=cost)
            return _must_wait(budget, limits, windows, full, calls=cost, priority=priority)
        return Granted(_count(tx, budget, windows, calls=calls, is_urgent=is_urgent))


def give_back(store: Store, tenant_id: str, block: Block, unused: int) -> None:
    """Gives the `unused` calls of `block` back, in one short transaction, to each window still the one it was counted in.

    The budget's waiters are woken in the same transaction when every limited window then has room
    for a call at normal priority, the urgent and the scheduled each when there is room for theirs; calls given back into the reserve alone wake nobody, and its
    high-priority waiters wake when their window ends. `unused` is kept between none and the
    block's calls: a host that reported more calls than it was granted gives nothing back, and
    never more than the block held.
    """
    unused = max(0, min(unused, block.calls))
    if unused == 0:
        return
    lengths = [length for length, _ in block.windows]
    starts = [start for _, start in block.windows]
    params = {"budget": block.budget, "lengths": lengths, "starts": starts, "unused": unused}
    params["unused_urgent"] = unused if block.is_urgent else 0
    with store.transaction(_context(tenant_id)) as tx:
        hold(tx, block.budget)  # every row of the budget, so the check below keeps the lock order
        tx.execute(_GIVE_BACK, params | {"now": tx.now(), "by": BUDGETS})
        for is_urgent in (True, False):
            if has_room(tx, block.budget, "normal", 1, is_urgent=is_urgent):
                wake(tx, block.budget, is_urgent=is_urgent)
