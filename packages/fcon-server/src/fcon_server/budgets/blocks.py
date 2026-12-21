"""Blocks of calls taken against a budget and given back (call-budgets, design decisions 3, 5 and 7; ADR 0047).

The supervisor takes a block when its task's host asks for calls, and gives the unused calls back
when the task ends, waits or asks again. A take checks and counts every window at once, in one
short transaction of its own: the day's window always, the others while they are limited. Rows
are locked in the order tenant, budget, length, so two takes never deadlock; a row whose window
has passed is counted afresh. The window rows are written here alone, stamped `system:budgets`,
without an audit record. Times are the database's clock's (ADR 0029).
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fcon_server.budgets.rules import (
    LENGTHS,
    SECONDS,
    Length,
    Limits,
    Priority,
    block_lasts_s,
    block_size,
    counted_lengths,
    estimate_never_fits,
    full_windows,
    never_fits,
)
from fcon_server.budgets.waits import wake
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store, Transaction

logger = logging.getLogger("fcon.budgets")

BUDGETS = "system:budgets"  # who the window rows' changes are by
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)  # windows are aligned to it (design decision 3)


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
    """A take with no room: wait until `until`, the end of the first full window, `window`."""

    budget: str
    until: datetime
    window: Length = "day"


@dataclass(frozen=True)
class NeverFits:
    """A call or a read that no window could ever hold at its priority, and why, naming the budget."""

    budget: str
    reason: str


@dataclass(frozen=True)
class _Limits:
    """A budget's row of limits, as the take reads it."""

    per_second: int | None
    per_minute: int | None
    per_hour: int | None
    per_day: int | None
    reserved_percent: int


@dataclass(frozen=True)
class _Window:
    """A window row, locked, with the current window's start and the database's time now."""

    length: Length
    used: int
    window_start: datetime
    current_start: datetime
    now: datetime

    @property
    def used_now(self) -> int:
        """The calls used in the current window: none when the row is of a window that has passed."""
        return 0 if self.window_start < self.current_start else self.used

    @property
    def start(self) -> datetime:
        """The window the take counts in: the current one, or the row's when another take has moved it on further."""
        return max(self.window_start, self.current_start)

    @property
    def ends_at(self) -> datetime:
        """When the window the take counts in ends."""
        return self.start + timedelta(seconds=SECONDS[self.length])


_LIMITS = """
    SELECT per_second, per_minute, per_hour, per_day, reserved_percent FROM fcon.budget
    WHERE tenant_id = %(tenant_id)s AND name = %(budget)s
"""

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

# The rows, locked shortest first (ADR 0047's lock order). The time is read in the next statement, once
# they are held: a take that waited for them across a window's end counts in the window it got them in.
_LOCK_WINDOWS = """
    SELECT id FROM fcon.budget_window
    WHERE tenant_id = %(tenant_id)s AND budget = %(budget)s AND length = ANY(%(lengths)s)
    ORDER BY CASE length WHEN 'second' THEN 1 WHEN 'minute' THEN 2 WHEN 'hour' THEN 3 ELSE 4 END
    FOR UPDATE
"""

# The rows held, with the current window's start and the time now, by the database's clock (ADR 0029).
_WINDOWS = """
    SELECT length, used, window_start,
        date_bin(
            CASE length WHEN 'second' THEN interval '1 second' WHEN 'minute' THEN interval '1 minute'
                WHEN 'hour' THEN interval '1 hour' ELSE interval '1 day' END,
            statement_timestamp(), %(epoch)s
        ) AS current_start,
        statement_timestamp() AS now
    FROM fcon.budget_window
    WHERE tenant_id = %(tenant_id)s AND budget = %(budget)s AND length = ANY(%(lengths)s)
    ORDER BY CASE length WHEN 'second' THEN 1 WHEN 'minute' THEN 2 WHEN 'hour' THEN 3 ELSE 4 END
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


def read_limits(tx: Transaction, budget: str) -> Limits:
    """The tenant's limits of `budget`; none set when it has no row."""
    found = tx.fetch_one(_Limits, _LIMITS, {"budget": budget})
    if found is None:
        return Limits()
    return Limits(found.per_second, found.per_minute, found.per_hour, found.per_day, found.reserved_percent)


def _locked_windows(tx: Transaction, budget: str, lengths: tuple[Length, ...]) -> list[_Window]:
    """The budget's rows of `lengths`, made when missing, locked shortest first."""
    params = {"budget": budget, "lengths": list(lengths), "epoch": EPOCH}
    ids = [new_id() for _ in lengths]
    tx.execute(_ADD_WINDOWS, params | {"ids": ids, "now": tx.now(), "by": BUDGETS})
    tx.execute(_LOCK_WINDOWS, params)
    return tx.fetch_all(_Window, _WINDOWS, params)


def _must_wait(budget: str, windows: list[_Window], full: tuple[Length, ...]) -> MustWait:
    """The wait until the first of the full windows ends."""
    first = min((window for window in windows if window.length in full), key=lambda window: window.ends_at)
    return MustWait(budget, first.ends_at, first.length)


def _count(tx: Transaction, budget: str, windows: list[_Window], *, calls: int, priority: Priority) -> Block:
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
    lasts_s = block_lasts_s(priority, to_shortest_end_s=to_shortest_end_s)
    started: tuple[tuple[Length, datetime], ...] = tuple((window.length, window.start) for window in windows)
    return Block(budget, calls, started, now + timedelta(seconds=lasts_s), lasts_s)


def take(  # noqa: PLR0913  # the store, whose budget, its priority, and the two numbers the host asked with
    store: Store, tenant_id: str, budget: str, priority: Priority, want: int, cost: int
) -> Granted | MustWait | NeverFits:
    """Takes a block of calls of the tenant's `budget` for work of `priority`, in one short transaction.

    `want` is the calls the host asked for, `cost` what its next call counts as. Gives the whole
    block, counted in every window; or, when a window has no room for it, the wait until the
    first full window ends, counting nothing; or, when the call is over a limit at this priority,
    that it never fits. Raises `ValueError` for a `want` or `cost` below one.
    """
    if want < 1 or cost < 1:
        raise ValueError(f"a take asks for at least one call, counted as at least one: want {want}, cost {cost}")
    with store.transaction(_context(tenant_id)) as tx:
        limits = read_limits(tx, budget)
        reason = never_fits(limits, budget, priority, cost=cost)
        if reason is not None:
            logger.warning("tenant %s: budget %s: a call never fits: %s", tenant_id, budget, reason)
            return NeverFits(budget, reason)
        windows = _locked_windows(tx, budget, counted_lengths(limits))
        calls = block_size(limits, want=want, cost=cost)
        used: dict[Length, int] = {window.length: window.used_now for window in windows}
        full = full_windows(limits, priority, used, calls=calls)
        if full:
            return _must_wait(budget, windows, full)
        return Granted(_count(tx, budget, windows, calls=calls, priority=priority))


def _has_room(tx: Transaction, budget: str) -> bool:
    """Whether every limited window of the budget has room for one more call at normal priority, by the rows held."""
    limits = read_limits(tx, budget)
    windows = tx.fetch_all(_Window, _WINDOWS, {"budget": budget, "lengths": list(LENGTHS), "epoch": EPOCH})
    used: dict[Length, int] = {window.length: window.used_now for window in windows}
    return not full_windows(limits, "normal", used, calls=1)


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
    params = {"budget": block.budget, "lengths": lengths, "epoch": EPOCH}
    with store.transaction(_context(tenant_id)) as tx:
        tx.execute(_LOCK_WINDOWS, params)
        tx.execute(
            _GIVE_BACK,
            params
            | {"unused": unused, "starts": [start for _, start in block.windows], "now": tx.now(), "by": BUDGETS},
        )
        if _has_room(tx, block.budget):
            wake(tx, block.budget)


def estimate_fits(store: Store, tenant_id: str, budget: str, priority: Priority, estimate: int) -> NeverFits | None:
    """Whether a read the source estimates at `estimate` calls could ever finish at `priority`; None when it could (R6.12)."""
    with store.transaction(_context(tenant_id)) as tx:
        limits = read_limits(tx, budget)
    reason = estimate_never_fits(limits, budget, priority, estimate=estimate)
    if reason is None:
        return None
    logger.warning("tenant %s: budget %s: a read never fits: %s", tenant_id, budget, reason)
    return NeverFits(budget, reason)
