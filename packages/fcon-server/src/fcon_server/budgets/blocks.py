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
from dataclasses import dataclass
from datetime import datetime, timedelta

from fcon_server.budgets.rules import (
    LENGTHS,
    PARKED_LENGTHS,
    Length,
    Limits,
    Priority,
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
from fcon_server.budgets.windows import EPOCH, Window, has_room, hold, read_limits
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store, Transaction

logger = logging.getLogger("fcon.budgets")

BUDGETS = "system:budgets"  # who the window rows' changes are by


@dataclass(frozen=True)
class Block:
    """Calls granted to one task at a time: how many, each window's start they were counted in, and their lifetime.

    `ends_at` is by the database's clock; `lasts_s` is how long from the take, for a host that
    counts on its own steady clock.
    """

    budget: str
    calls: int
    windows: tuple[tuple[Length, datetime], ...]
    ends_at: datetime
    lasts_s: float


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
    priority, in `most_window`: work that has spent more than that since its last progress could
    never finish, however its calls spread over shorter windows. A window no longer than `SHORT_WAIT_S` is waited in place, not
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

    def never_finishes(self, spent: int, cost: int) -> str | None:
        """Why work that spent `spent` calls since its last progress, and asks for a call of `cost`, never finishes; else None.

        Waiting would replay those calls in the next window and stop at the same point, for ever
        (convention 19). The reason says what to do.
        """
        if self.most_calls is None or self.most_window is None or spent + cost <= self.most_calls:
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


# Each counted window gets its row the first time, its start by the database's clock (date_bin, aligned
# to the epoch); a row there already is left as it is. Inserted in the order given, the lock order.
_ADD_WINDOWS = """
    INSERT INTO fcon.budget_window
        (tenant_id, id, budget, length, window_start, used, created_at, created_by, updated_at, updated_by, row_version)
    SELECT given.tenant_id, given.id, %(budget)s, given.length, given.start, 0, %(now)s, %(by)s, %(now)s, %(by)s, 1
    FROM (
        SELECT %(tenant_id)s::text AS tenant_id, length, id, place,
            date_bin(
                CASE length WHEN 'second' THEN interval '1 second' WHEN 'minute' THEN interval '1 minute'
                    WHEN 'hour' THEN interval '1 hour' ELSE interval '1 day' END,
                statement_timestamp(), %(epoch)s
            ) AS start
        FROM unnest(%(lengths)s::text[], %(ids)s::uuid[]) WITH ORDINALITY AS listed (length, id, place)
    ) AS given
    WHERE given.tenant_id = %(tenant_id)s
    ORDER BY given.place
    ON CONFLICT (tenant_id, budget, length) DO NOTHING
"""

# The block counted in the windows the take checked: a row of a window that has passed starts afresh;
# a start is never moved back.
_COUNT = """
    UPDATE fcon.budget_window AS window_
    SET used = CASE WHEN window_.window_start < counted.start THEN 0 ELSE window_.used END + %(calls)s,
        window_start = greatest(window_.window_start, counted.start),
        updated_at = %(now)s, updated_by = %(by)s, row_version = window_.row_version + 1
    FROM unnest(%(lengths)s::text[], %(starts)s::timestamptz[]) AS counted (length, start)
    WHERE window_.tenant_id = %(tenant_id)s AND window_.budget = %(budget)s AND window_.length = counted.length
"""

# Only from a window whose start is still the block's: a window that has moved on keeps its count.
_GIVE_BACK = """
    UPDATE fcon.budget_window AS window_
    SET used = greatest(window_.used - %(unused)s, 0),
        updated_at = %(now)s, updated_by = %(by)s, row_version = window_.row_version + 1
    FROM unnest(%(lengths)s::text[], %(starts)s::timestamptz[]) AS counted (length, start)
    WHERE window_.tenant_id = %(tenant_id)s AND window_.budget = %(budget)s AND window_.length = counted.length
        AND window_.window_start = counted.start
"""


def _context(tenant_id: str) -> Context:
    """The budget service's context in the tenant `tenant_id`, which the claimed task gave."""
    return Context(tenant_id=tenant_id, actor=BUDGETS, request_id=f"budgets-{new_id()}")


def _locked_windows(tx: Transaction, budget: str) -> list[Window]:
    """The budget's rows of every length, made when missing, held shortest first.

    Every length has a row, limited or not, so the rows a take holds never grow while it holds
    them: a row made after others were held would break the lock order.
    """
    params = {"budget": budget, "lengths": list(LENGTHS), "epoch": EPOCH}
    ids = [new_id() for _ in LENGTHS]
    tx.execute(_ADD_WINDOWS, params | {"ids": ids, "now": tx.now(), "by": BUDGETS})
    return hold(tx, budget)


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
    return MustWait(budget, first.ends_at, first.length, calls, priority, most_calls, most_window, waits_s)


def _count(tx: Transaction, budget: str, windows: list[Window], *, calls: int, priority: Priority) -> Block:
    """Counts `calls` in each window and gives the block, lasting until the shortest window ends (normal: 10 s at most)."""
    tx.execute(
        _COUNT,
        {
            "budget": budget,
            "calls": calls,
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
    return Block(budget, calls, started, now + timedelta(seconds=lasts_s), lasts_s)


def take(  # noqa: PLR0913  # the store, whose budget, its priority, and the two numbers the host asked with
    store: Store, tenant_id: str, budget: str, priority: Priority, want: int, cost: int
) -> Granted | MustWait | NeverFits:
    """Takes a block of calls of the tenant's `budget` for work of `priority`, in one short transaction.

    `want` is the calls the host asked for, `cost` what its next call counts as. Gives the whole
    block, counted in every window, or only what is left when that still pays for the call (so a
    batch that fits its window can finish); or, when a window has no room for it, the wait until the
    first full window ends, counting nothing; or, when the call is over a limit at this priority,
    that it never fits. Raises `ValueError` for a `want` or `cost` below one.
    """
    if want < 1 or cost < 1:
        raise ValueError(f"a take asks for at least one call, counted as at least one: want {want}, cost {cost}")
    with store.transaction(_context(tenant_id)) as tx:
        held = _locked_windows(tx, budget)  # before the limits, so a change to them that this waited for is seen
        limits = read_limits(tx, budget)
        reason = never_fits(limits, budget, priority, cost=cost)
        if reason is not None:
            logger.warning("tenant %s: budget %s: a call never fits: %s", tenant_id, budget, reason)
            return NeverFits(budget, reason)
        counted = counted_lengths(limits)
        windows = [window for window in held if window.length in counted]
        calls = block_size(limits, want=want, cost=cost)
        used: dict[Length, int] = {window.length: window.used_now for window in windows}
        full = full_windows(limits, priority, used, calls=calls)
        room = room_left(limits, priority, used)
        if full and room is not None and cost <= room < calls:  # the call fits: what is left, not a whole block
            calls, full = room, ()
        if full:  # no room even for the call: wait for room for it, as a take then grants what is left
            full = full_windows(limits, priority, used, calls=cost)
            return _must_wait(budget, limits, windows, full, calls=cost, priority=priority)
        return Granted(_count(tx, budget, windows, calls=calls, priority=priority))


def give_back(store: Store, tenant_id: str, block: Block, unused: int) -> None:
    """Gives the `unused` calls of `block` back, in one short transaction, to each window still the one it was counted in.

    The budget's waiters are woken in the same transaction when every limited window then has room
    for a call at normal priority; calls given back into the reserve alone wake nobody, and its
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
    with store.transaction(_context(tenant_id)) as tx:
        hold(tx, block.budget)  # every row of the budget, so the check below keeps the lock order
        tx.execute(_GIVE_BACK, params | {"now": tx.now(), "by": BUDGETS})
        if has_room(tx, block.budget, "normal", 1):
            wake(tx, block.budget)
