"""A budget's limits, as an operator sets, clears and lists them (call-budgets, design decisions 2 and 3).

One row of `fcon.budget` per budget an operator set: a limit per window, each optional, and the
share of each kept for high priority. Written through the store's helpers, so every change is
audited with the caller's reason; a protected environment refuses a change without one, as it
does every change made through the API (`fcon_server.api.environment`). A wrong name or value is
refused and the refusal audited. A change wakes the budget's waiters in its own transaction,
since they may fit now. Cleared to nulls, never deleted.

The list holds every budget a dataset or route in the code names, an operator set or a take
counted, with its limits and the calls each counted window has used now.
"""

import logging
import re
from dataclasses import dataclass, fields
from datetime import datetime
from uuid import UUID

from fcon_server.api.environment import Environment, require_a_reason
from fcon_server.budgets.rules import LENGTHS, Length, Limits, counted_lengths, leaves_nothing_for_normal
from fcon_server.budgets.waits import wake
from fcon_server.budgets.windows import EPOCH, hold, read_limits
from fcon_server.store.tables import BUDGET
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require

logger = logging.getLogger("fcon.budgets")

NAME = re.compile(r"[a-z][a-z0-9-]{0,63}")  # a budget's name, the rule of a connection's (the table's check too)
MOST_CALLS = 1_000_000_000  # a limit is never higher: the column is an integer
MOST_RESERVED = 90  # percent (design decision 2)
_PER = {"per_second": "a second", "per_minute": "a minute", "per_hour": "an hour", "per_day": "a day"}


@dataclass(frozen=True)
class NewLimits:
    """The limits a set gives: each window's calls and the reserved percent, None for one it leaves as it is."""

    per_second: int | None = None
    per_minute: int | None = None
    per_hour: int | None = None
    per_day: int | None = None
    reserved_percent: int | None = None

    def given(self) -> dict[str, int]:
        """The values given, by column."""
        return {each.name: value for each in fields(self) if (value := getattr(self, each.name)) is not None}


@dataclass(frozen=True)
class WindowUse:
    """The calls a budget has used in its current window of one length, and when that window started."""

    length: Length
    used: int
    window_start: datetime


@dataclass(frozen=True)
class ListedBudget:
    """A budget as the list shows it: its limits, whether the code names it, and its counted windows' use, shortest first."""

    name: str
    per_second: int | None
    per_minute: int | None
    per_hour: int | None
    per_day: int | None
    reserved_percent: int
    is_named_in_code: bool
    windows: tuple[WindowUse, ...]


class LimitsRefusedError(ValueError):
    """A budget's name, or a limit given for it, that cannot be taken."""


@dataclass(frozen=True)
class _Row:
    """A budget's row, locked for a change."""

    id: UUID
    per_second: int | None
    per_minute: int | None
    per_hour: int | None
    per_day: int | None
    reserved_percent: int
    row_version: int


@dataclass(frozen=True)
class _Named:
    """A budget's name, as the list's first query reads it."""

    name: str
    is_named_in_code: bool


@dataclass(frozen=True)
class _Use:
    """A window row's use now, with its budget."""

    budget: str
    length: Length
    used: int
    window_start: datetime


_HELD = """
    SELECT id, per_second, per_minute, per_hour, per_day, reserved_percent, row_version FROM fcon.budget
    WHERE tenant_id = %(tenant_id)s AND name = %(name)s
    FOR UPDATE
"""

# Every budget the code's datasets and routes name, an operator set or a take counted; or only `name`.
_NAMES = """
    SELECT name, bool_or(is_named_in_code) AS is_named_in_code
    FROM (
        SELECT (code.definition ->> 'budget') COLLATE pg_c_utf8 AS name, true AS is_named_in_code
        FROM fcon.catalog_entry AS entry
        JOIN fcon.catalog_definition AS code
            ON code.tenant_id = entry.tenant_id AND code.package_version_id = entry.package_version_id
                AND code.entry_id = entry.id
        WHERE entry.tenant_id = %(tenant_id)s AND code.tenant_id = %(tenant_id)s
            AND entry.is_in_code AND entry.kind IN ('dataset', 'route')
            AND jsonb_typeof(code.definition -> 'budget') = 'string'
        UNION ALL
        SELECT name, false FROM fcon.budget WHERE tenant_id = %(tenant_id)s
        UNION ALL
        SELECT budget, false FROM fcon.budget_window WHERE tenant_id = %(tenant_id)s
    ) AS named
    WHERE %(name)s::text IS NULL OR name = %(name)s
    GROUP BY name
    ORDER BY name COLLATE "und-x-icu"
"""

# Each window row's calls used now, and its current window's start (as `fcon_server.budgets.blocks` reckons
# it): none used in a window that has passed, which the next take resets; a row a take has moved on
# further keeps its own start.
_USE = """
    SELECT budget, length, CASE WHEN window_start < current_start THEN 0 ELSE used END AS used,
        greatest(window_start, current_start) AS window_start
    FROM (
        SELECT budget, length, used, window_start,
            date_bin(('1 ' || length)::interval, statement_timestamp(), %(epoch)s) AS current_start
        FROM fcon.budget_window
        WHERE tenant_id = %(tenant_id)s AND (%(name)s::text IS NULL OR budget = %(name)s)
    ) AS window_
"""


def _check(name: str, limits: NewLimits) -> None:
    """Raises `LimitsRefusedError` for a name that is not a budget's, a limit out of range, or nothing given."""
    if not NAME.fullmatch(name):
        raise LimitsRefusedError(f"{name!r} is not a budget's name")
    given = limits.given()
    if not given:
        raise LimitsRefusedError("no limit to set: give at least one")
    for column, value in given.items():
        if column == "reserved_percent" and not 0 <= value <= MOST_RESERVED:
            raise LimitsRefusedError(f"the reserved share is a whole percent from 0 to {MOST_RESERVED}: {value}")
        if column != "reserved_percent" and value < 1:
            raise LimitsRefusedError(f"a limit is a whole number of calls from 1 up: {column} {value}")
        if column != "reserved_percent" and value > MOST_CALLS:
            raise LimitsRefusedError(f"a limit is at most {MOST_CALLS} calls: {column} {value}")


def _refused(store: Store, caller: Caller, name: str, refused: LimitsRefusedError) -> None:
    """Writes the `refused` audit record of a change, in a transaction of its own."""
    with store.transaction(caller.context) as tx:
        tx.refuse(BUDGET, name, f"{refused}.")


def _said(limits: Limits) -> str:
    """The limits in a log line: "100 a day, 0% reserved", or "no limit"."""
    limited = [f"{value} {_PER[each]}" for each in _PER if (value := getattr(limits, each)) is not None]
    return ", ".join([*limited, f"{limits.reserved_percent}% reserved"]) if limited else "no limit"


def _listed(tx: Transaction, name: str | None) -> list[ListedBudget]:
    """The budgets listed, or only `name`, with their limits and each counted window's use now."""
    named = tx.fetch_all(_Named, _NAMES, {"name": name})
    uses = tx.fetch_all(_Use, _USE, {"name": name, "epoch": EPOCH})
    listed: list[ListedBudget] = []
    for each in named:
        limits = read_limits(tx, each.name)
        counted = counted_lengths(limits)
        windows = sorted(
            (WindowUse(use.length, use.used, use.window_start) for use in uses if use.budget == each.name),
            key=lambda window: LENGTHS.index(window.length),
        )
        listed.append(
            ListedBudget(
                each.name,
                limits.per_second,
                limits.per_minute,
                limits.per_hour,
                limits.per_day,
                limits.reserved_percent,
                each.is_named_in_code,
                tuple(window for window in windows if window.length in counted),
            )
        )
    return listed


def _shown(tx: Transaction, name: str) -> ListedBudget:
    """The budget `name` as the list shows it, whether or not anything names it or it has a row."""
    found = _listed(tx, name)
    if found:
        return found[0]
    return ListedBudget(name, None, None, None, None, 0, is_named_in_code=False, windows=())


def list_budgets(store: Store, caller: Caller) -> list[ListedBudget]:
    """Every budget of the tenant the code names, an operator set or a take counted, by name; for anyone who may see settings."""
    require(store, caller, Action.SEE_SETTINGS)
    with store.transaction(caller.context) as tx:
        return _listed(tx, None)


def set_limits(store: Store, caller: Caller, environment: Environment, name: str, limits: NewLimits) -> ListedBudget:
    """Sets the limits `limits` gives of the budget `name`, keeping the others; for an operator.

    Wakes the budget's waiters in the same transaction, and gives the budget as it is now. Raises
    `NotAllowedError` below an operator, `LimitsRefusedError` for a wrong name or value or a reserve
    that, with the limits kept, leaves no call for normal-priority work in a window, and, in a
    protected environment without a reason, `NeedsAReasonError`; each refusal audited.
    """
    require(store, caller, Action.CHANGE_BUDGETS)
    try:
        _check(name, limits)
        require_a_reason(store, caller, environment, (BUDGET, name))
        return _set(store, caller, name, limits.given())
    except LimitsRefusedError as refused:
        _refused(store, caller, name, refused)
        raise


def _set(store: Store, caller: Caller, name: str, given: dict[str, int]) -> ListedBudget:
    """Writes the `given` limits of the budget `name`, wakes its waiters, and gives it as it is now.

    Raises `LimitsRefusedError`, writing nothing, when with the limits kept its reserve would leave
    no call for normal-priority work in a window.
    """
    with store.transaction(caller.context) as tx:
        hold(tx, name)  # windows first, as a park locks them: a park checking the old limits waits for this change
        row = tx.fetch_one(_Row, _HELD, {"name": name})
        kept = {} if row is None else {column: getattr(row, column) for column in (*_PER, "reserved_percent")}
        reason = leaves_nothing_for_normal(Limits(**(kept | given)))
        if reason is not None:
            raise LimitsRefusedError(reason)
        if row is None:
            tx.insert(BUDGET, {"name": name, **given})
        elif any(getattr(row, column) != value for column, value in given.items()):
            tx.update(BUDGET, {"id": row.id}, given, row.row_version)
        wake(tx, name)
        shown = _shown(tx, name)
        logger.info("tenant %s: budget %s: limits set: %s", tx.tenant_id, name, _said(read_limits(tx, name)))
    return shown


def clear_limits(store: Store, caller: Caller, environment: Environment, name: str) -> ListedBudget:
    """Clears every limit of the budget `name` and its reserved share, so it limits nothing; for an operator.

    A budget never set, or cleared already, is left as it is. Wakes the budget's waiters, and gives
    the budget as it is now. Raises as `set_limits` does for the caller's role and a missing reason.
    """
    require(store, caller, Action.CHANGE_BUDGETS)
    require_a_reason(store, caller, environment, (BUDGET, name))
    cleared = {column: None for column in _PER} | {"reserved_percent": 0}
    with store.transaction(caller.context) as tx:
        hold(tx, name)  # windows first, as a park locks them: a park checking the old limits waits for this change
        row = tx.fetch_one(_Row, _HELD, {"name": name})
        if row is not None and any(getattr(row, column) != value for column, value in cleared.items()):
            tx.update(BUDGET, {"id": row.id}, cleared, row.row_version)
        wake(tx, name)
        logger.info("tenant %s: budget %s: limits cleared", tx.tenant_id, name)
        return _shown(tx, name)
