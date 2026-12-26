"""A budget's limits and window rows as a transaction reads them (call-budgets, design decision 3; ADR 0048).

The take, the give-back and the park each lock the budget's window rows before anything else, in
the order tenant, budget, length (shortest first), so none of them deadlocks with another; then
they read each row with the current window's start and the time now, by the database's clock
(ADR 0029), in a statement after the lock, so one that waited for the rows across a window's end
reads the window it got them in. A row whose window has passed is counted afresh; a row another
take has moved on further keeps its own start.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fcon_server.budgets.rules import KEPT_PERCENT, LENGTHS, SECONDS, Length, Limits, Priority, Used, full_windows
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Transaction

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)  # windows are aligned to it (design decision 3)
BUDGETS = "system:budgets"  # who the window rows' changes are by


@dataclass(frozen=True)
class _Limits:
    """A budget's row of limits, as it is read."""

    per_second: int | None
    per_minute: int | None
    per_hour: int | None
    per_day: int | None
    reserved_percent: int
    is_share_kept: bool


@dataclass(frozen=True)
class Window:
    """A window row, held, with the current window's start and the database's time now."""

    length: Length
    used: int
    used_urgent: int
    window_start: datetime
    current_start: datetime
    now: datetime

    def used_now(self, *, is_urgent: bool) -> Used:
        """The calls used in the current window, in all and by urgent work, or by scheduled: none when the row's has passed.

        An older release resets a row without its urgent calls, so they never count as more than all.
        """
        if self.window_start < self.current_start:
            return Used()
        urgent = min(self.used_urgent, self.used)
        return Used(self.used, urgent if is_urgent else self.used - urgent)

    @property
    def start(self) -> datetime:
        """The window counted in: the current one, or the row's when another take has moved it on further."""
        return max(self.window_start, self.current_start)

    @property
    def ends_at(self) -> datetime:
        """When the window counted in ends."""
        return self.start + timedelta(seconds=SECONDS[self.length])


# With whether a share is kept: a dataset in the code reads through the budget from a source that can
# fetch by key, which urgent work needs (ADR 0055).
_LIMITS = """
    SELECT per_second, per_minute, per_hour, per_day, reserved_percent,
        EXISTS (
            SELECT FROM fcon.catalog_entry AS dataset
            JOIN fcon.catalog_definition AS code
                ON code.tenant_id = dataset.tenant_id AND code.package_version_id = dataset.package_version_id
                    AND code.entry_id = dataset.id
            WHERE dataset.tenant_id = %(tenant_id)s AND code.tenant_id = %(tenant_id)s AND dataset.kind = 'dataset' AND dataset.is_in_code
                AND code.definition ->> 'budget' = budget.name AND code.definition -> 'source' -> 'implements' ? 'fetch'
        ) AS is_share_kept
    FROM fcon.budget AS budget
    WHERE budget.tenant_id = %(tenant_id)s AND budget.name = %(budget)s
"""

# The rows, locked shortest first (ADR 0048's lock order). The time is read in the next statement.
_LOCK = """
    SELECT id FROM fcon.budget_window
    WHERE tenant_id = %(tenant_id)s AND budget = %(budget)s AND length = ANY(%(lengths)s)
    ORDER BY CASE length WHEN 'second' THEN 1 WHEN 'minute' THEN 2 WHEN 'hour' THEN 3 ELSE 4 END
    FOR UPDATE
"""

# The rows held, with the current window's start and the time now, by the database's clock (ADR 0029).
_HELD = """
    SELECT length, used, used_urgent, window_start,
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
    kept = KEPT_PERCENT if found.is_share_kept else 0
    return Limits(found.per_second, found.per_minute, found.per_hour, found.per_day, found.reserved_percent, kept)


def hold(tx: Transaction, budget: str, lengths: tuple[Length, ...] = LENGTHS) -> list[Window]:
    """Locks the budget's rows of `lengths`, shortest first, then reads them with the time now; gives them shortest first."""
    params = {"budget": budget, "lengths": list(lengths), "epoch": EPOCH}
    tx.execute(_LOCK, params)
    return tx.fetch_all(Window, _HELD, params)


def full_until(
    tx: Transaction, budget: str, priority: Priority, calls: int, *, is_urgent: bool = False
) -> datetime | None:
    """When the first window with no room for `calls` more at `priority`, of urgent or scheduled work, ends; None when all have room.

    Locks all its rows first.
    """
    windows = hold(tx, budget)
    used: dict[Length, Used] = {window.length: window.used_now(is_urgent=is_urgent) for window in windows}
    full = full_windows(read_limits(tx, budget), priority, used, calls=calls)
    return min((window.ends_at for window in windows if window.length in full), default=None)


def has_room(tx: Transaction, budget: str, priority: Priority, calls: int, *, is_urgent: bool = False) -> bool:
    """Whether every limited window has room for `calls` more at `priority`, of urgent or scheduled work; locks all its rows first."""
    return full_until(tx, budget, priority, calls, is_urgent=is_urgent) is None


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


def made_and_held(tx: Transaction, budget: str) -> list[Window]:
    """The budget's rows of every length, made when missing, held shortest first.

    Every length has a row, limited or not, so the rows a take holds never grow while it holds
    them: a row made after others were held would break the lock order. A change of limits makes
    them too, so a budget never used yet still has rows for it and a take to lock in turn
    (adversarial round 4: else a take and the change missed each other, and the wake was lost).
    """
    params = {"budget": budget, "lengths": list(LENGTHS), "epoch": EPOCH}
    ids = [new_id() for _ in LENGTHS]
    tx.execute(_ADD_WINDOWS, params | {"ids": ids, "now": tx.now(), "by": BUDGETS})
    return hold(tx, budget)
