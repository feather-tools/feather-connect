"""A flow's readiness periods as an operator sees and closes them (events-and-readiness, design decision 8; R8.4).

`flow_periods` lists a waiting flow's periods, newest first, with their state and what each waits
for; `close_period` closes one, making its row when the check has not yet, through the store's
insert or update, so the close carries its audit record with who and why (the context's reason).
The `fcon readiness` commands call them; the leader's check (`fcon_server.events.readiness`) then
counts a closed period as ready.
"""

from dataclasses import dataclass
from datetime import date, datetime, time
from uuid import UUID
from zoneinfo import ZoneInfo

from fcon_server.events.readiness_facts import WaitingFlow
from fcon_server.events.readiness_rules import Period, period_of
from fcon_server.store.context import Context
from fcon_server.store.tables import READINESS_PERIOD
from fcon_server.store.transaction import Store, Transaction

SHOWN = 200  # the newest periods a listing shows


class NoSuchFlowError(LookupError):
    """No flow in the code has the name given."""


class NotWaitingError(ValueError):
    """The flow runs on a schedule or by hand: it has no periods."""


class NotAPeriodStartError(ValueError):
    """The time given is not when one of the flow's periods starts; the message says why."""


@dataclass(frozen=True)
class PeriodShown:
    """One period as the commands show it: its start, split value, state, whether closed, what it waits for, its firing."""

    starts_at: datetime
    split_value: str
    state: str
    is_closed: bool
    waiting_for: list[str]
    firing: int


@dataclass(frozen=True)
class _Row:
    """A period's row, as closing reads it."""

    id: UUID
    is_closed: bool
    row_version: int


# The flow by its full name, as the leader's scan gives it, in the caller's tenant.
_FLOW = """
    SELECT flow.tenant_id, flow.id AS flow_id, flow.name, version.version AS package_version,
        code.definition -> 'ready' AS ready, code.definition -> 'slices' AS slices,
        coalesce(code.definition -> 'settings', '{}'::jsonb) AS chosen
    FROM fcon.catalog_entry AS flow
    JOIN fcon.package_version AS version ON version.tenant_id = %(tenant_id)s AND version.id = flow.package_version_id
    JOIN fcon.catalog_definition AS code
        ON code.tenant_id = %(tenant_id)s AND code.package_version_id = flow.package_version_id
            AND code.entry_id = flow.id
    WHERE flow.tenant_id = %(tenant_id)s AND flow.kind = 'flow' AND flow.is_in_code AND flow.name = %(name)s
"""

_PERIODS = """
    SELECT starts_at, split_value, state, is_closed, waiting_for, firing FROM fcon.readiness_period
    WHERE tenant_id = %(tenant_id)s AND flow_id = %(flow_id)s
    ORDER BY starts_at DESC, split_value
    LIMIT %(shown)s
"""

_PERIOD = """
    SELECT id, is_closed, row_version FROM fcon.readiness_period
    WHERE tenant_id = %(tenant_id)s AND flow_id = %(flow_id)s AND starts_at = %(starts_at)s
        AND split_value = %(split_value)s
    FOR UPDATE
"""


def _waiting_flow(tx: Transaction, name: str) -> WaitingFlow:
    """The flow `name`; raises `NoSuchFlowError` when the code has none, `NotWaitingError` when it does not wait."""
    flow = tx.fetch_one(WaitingFlow, _FLOW, {"name": name})
    if flow is None:
        raise NoSuchFlowError(name)
    if not flow.ready:
        raise NotWaitingError(name)
    return flow


def flow_periods(store: Store, context: Context, name: str) -> list[PeriodShown]:
    """The newest `SHOWN` periods of the waiting flow `name`, newest first, then by split value."""
    with store.transaction(context) as tx:
        flow = _waiting_flow(tx, name)
        return tx.fetch_all(PeriodShown, _PERIODS, {"flow_id": flow.flow_id, "shown": SHOWN})


def period_starting(flow: WaitingFlow, text: str) -> Period:
    """The flow's period starting at `text`: a date (its first period that day) or a time, in the flow's time zone.

    Raises `NotAPeriodStartError` for a text that is neither, or not when a period starts.
    """
    zone = ZoneInfo(flow.time_zone)
    try:
        starts = datetime.combine(date.fromisoformat(text), time(), zone)
    except ValueError:
        try:
            starts = datetime.fromisoformat(text)
        except ValueError:
            raise NotAPeriodStartError(f"{text} is not a date or a time, such as 2026-10-18") from None
    starts = starts if starts.tzinfo is not None else starts.replace(tzinfo=zone)
    period = period_of(starts, flow.length, flow.time_zone)
    if period.starts_at != starts:
        raise NotAPeriodStartError(f"{text} is not when a period of {flow.name} starts ({flow.length}s in {zone})")
    return period


def _split_value(flow: WaitingFlow, split: str | None) -> str:
    """The split value closed: the one given when the flow is split, none when it is not."""
    if flow.split is not None and split is None:
        raise NotAPeriodStartError(f"{flow.name} is split by {flow.split}: give the value to close")
    if flow.split is None and split is not None:
        raise NotAPeriodStartError(f"{flow.name} is not split: give no split value")
    return split or ""


def close_period(store: Store, context: Context, name: str, starts: str, split: str | None) -> bool:
    """Closes the period of the flow `name` starting at `starts` (and `split`, its split value); gives whether it was open.

    Made closed when it has no row yet, else updated, through the store with the audit record of
    the context's reason; a row a check made meanwhile is read again, locked, and updated
    (#37 adversarial A18). Raises `NoSuchFlowError`, `NotWaitingError` or `NotAPeriodStartError`.
    """
    with store.transaction(context) as tx:
        flow = _waiting_flow(tx, name)
        period = period_starting(flow, starts)
        split_value = _split_value(flow, split)
        key = {"flow_id": flow.flow_id, "starts_at": period.starts_at, "split_value": split_value}
        row = tx.fetch_one(_Row, _PERIOD, key)
        if row is None:
            made = {"ends_at": period.ends_at, "state": "waiting", "is_closed": True}
            if tx.insert_if_absent(READINESS_PERIOD, key | made) is not None:
                return True
            row = tx.fetch_one(_Row, _PERIOD, key)
        if row is None:  # pragma: no cover - the row that stopped the insert is committed, so it is read
            raise LookupError(key)
        if row.is_closed:
            return False
        tx.update(READINESS_PERIOD, {"id": row.id}, {"is_closed": True}, row.row_version)
        return True
