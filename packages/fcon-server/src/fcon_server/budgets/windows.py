"""A budget's limits and window rows as a transaction reads them (call-budgets, design decision 3; ADR 0047).

The take, the give-back and the park each lock the budget's window rows before anything else, in
the order tenant, budget, length (shortest first), so none of them deadlocks with another; then
they read each row with the current window's start and the time now, by the database's clock
(ADR 0029), in a statement after the lock, so one that waited for the rows across a window's end
reads the window it got them in. A row whose window has passed is counted afresh; a row another
take has moved on further keeps its own start.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fcon_server.budgets.rules import LENGTHS, SECONDS, Length, Limits, Priority, full_windows
from fcon_server.store.transaction import Transaction

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)  # windows are aligned to it (design decision 3)


@dataclass(frozen=True)
class _Limits:
    """A budget's row of limits, as it is read."""

    per_second: int | None
    per_minute: int | None
    per_hour: int | None
    per_day: int | None
    reserved_percent: int


@dataclass(frozen=True)
class Window:
    """A window row, held, with the current window's start and the database's time now."""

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
        """The window counted in: the current one, or the row's when another take has moved it on further."""
        return max(self.window_start, self.current_start)

    @property
    def ends_at(self) -> datetime:
        """When the window counted in ends."""
        return self.start + timedelta(seconds=SECONDS[self.length])


_LIMITS = """
    SELECT per_second, per_minute, per_hour, per_day, reserved_percent FROM fcon.budget
    WHERE tenant_id = %(tenant_id)s AND name = %(budget)s
"""

# The rows, locked shortest first (ADR 0047's lock order). The time is read in the next statement.
_LOCK = """
    SELECT id FROM fcon.budget_window
    WHERE tenant_id = %(tenant_id)s AND budget = %(budget)s AND length = ANY(%(lengths)s)
    ORDER BY CASE length WHEN 'second' THEN 1 WHEN 'minute' THEN 2 WHEN 'hour' THEN 3 ELSE 4 END
    FOR UPDATE
"""

# The rows held, with the current window's start and the time now, by the database's clock (ADR 0029).
_HELD = """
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


def read_limits(tx: Transaction, budget: str) -> Limits:
    """The tenant's limits of `budget`; none set when it has no row."""
    found = tx.fetch_one(_Limits, _LIMITS, {"budget": budget})
    if found is None:
        return Limits()
    return Limits(found.per_second, found.per_minute, found.per_hour, found.per_day, found.reserved_percent)


def hold(tx: Transaction, budget: str, lengths: tuple[Length, ...] = LENGTHS) -> list[Window]:
    """Locks the budget's rows of `lengths`, shortest first, then reads them with the time now; gives them shortest first."""
    params = {"budget": budget, "lengths": list(lengths), "epoch": EPOCH}
    tx.execute(_LOCK, params)
    return tx.fetch_all(Window, _HELD, params)


def has_room(tx: Transaction, budget: str, priority: Priority, calls: int) -> bool:
    """Whether every limited window of the budget has room for `calls` more at `priority`; locks all its rows first."""
    windows = hold(tx, budget)
    used: dict[Length, int] = {window.length: window.used_now for window in windows}
    return not full_windows(read_limits(tx, budget), priority, used, calls=calls)
