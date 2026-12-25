"""A flow's readiness periods as an operator sees and closes them (events-and-readiness, design decision 8; R8.4).

`flow_periods` lists a waiting flow's periods, newest first, with their state and what each waits
for; `close_period` closes one, making its row when the check has not yet, through the store's
insert or update, so the close carries its audit record with who and why (the context's reason).
`periods_page` gives the dashboard's page of them, of every flow that waits or of one. A split value is a
slice's value, so the page hides it, in what a period waits for too, when a dataset the flow waits for
names a field personal (dashboard-pages, design decision 2): simpler than telling which field, and never less.
The `fcon readiness` commands call the first two; the leader's check (`fcon_server.events.readiness`) then
counts a closed period as ready.
"""

from dataclasses import dataclass, replace
from datetime import date, datetime, time
from uuid import UUID
from zoneinfo import ZoneInfo

from fcon_server.dashboard.paging import Key
from fcon_server.data.masking import HIDDEN, personal_of
from fcon_server.events.readiness_facts import WaitingFlow
from fcon_server.events.readiness_rules import Period, period_of
from fcon_server.store.context import Context
from fcon_server.store.tables import READINESS_PERIOD
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require

SHOWN = 200  # the newest periods a listing shows
PAGE = 25  # periods a page shows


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


@dataclass(frozen=True)
class FlowPeriod:
    """A period of a flow that waits for its data, as the page shows it, and the run it last started, if any."""

    id: UUID
    flow: str
    starts_at: datetime
    split_value: str
    state: str
    is_closed: bool
    waiting_for: list[str]
    firing: int
    run_id: UUID | None
    fired_at: datetime | None


@dataclass(frozen=True)
class PeriodsPage:
    """A page of periods, newest first, the key older ones start before (None: no older), and the flows that wait."""

    periods: tuple[FlowPeriod, ...]
    older: Key | None
    flows: tuple[str, ...]


@dataclass(frozen=True)
class _FlowName:
    """A flow's name."""

    name: str


_WAITING_FLOWS = """
    SELECT flow.name
    FROM fcon.catalog_entry AS flow
    JOIN fcon.catalog_definition AS code
        ON code.tenant_id = %(tenant_id)s AND code.package_version_id = flow.package_version_id
            AND code.entry_id = flow.id
    WHERE flow.tenant_id = %(tenant_id)s AND flow.kind = 'flow' AND flow.is_in_code
        AND jsonb_typeof(code.definition -> 'ready') = 'object'
    ORDER BY flow.name COLLATE "und-x-icu"
"""
# Newest first, by the index readiness_period_starts_at.
_PAGE = """
    SELECT period.id, flow.name AS flow, period.starts_at, period.split_value, period.state, period.is_closed,
        period.waiting_for, period.firing, period.run_id, period.fired_at
    FROM fcon.readiness_period AS period
    JOIN fcon.catalog_entry AS flow ON flow.tenant_id = %(tenant_id)s AND flow.id = period.flow_id
    WHERE period.tenant_id = %(tenant_id)s AND flow.is_in_code
        AND (%(flow)s::text IS NULL OR flow.name = %(flow)s)
        AND (%(before_at)s::timestamptz IS NULL OR (period.starts_at, period.id) < (%(before_at)s, %(before_id)s))
    ORDER BY period.starts_at DESC, period.id DESC
    LIMIT %(limit)s
"""


@dataclass(frozen=True)
class _Waited:
    """A dataset a flow split by a slice's field waits for."""

    flow: str
    dataset_id: UUID


_SPLIT_FLOWS_WAIT_FOR = """
    SELECT flow.name AS flow, dataset.id AS dataset_id
    FROM fcon.catalog_entry AS flow
    JOIN fcon.catalog_definition AS code
        ON code.tenant_id = %(tenant_id)s AND code.package_version_id = flow.package_version_id
            AND code.entry_id = flow.id
    CROSS JOIN LATERAL jsonb_array_elements(code.definition -> 'ready' -> 'datasets') AS waited
    JOIN fcon.catalog_entry AS dataset
        ON dataset.tenant_id = %(tenant_id)s AND dataset.kind = 'dataset' AND dataset.name = waited ->> 'dataset'
    WHERE flow.tenant_id = %(tenant_id)s AND flow.kind = 'flow' AND flow.is_in_code
        AND jsonb_typeof(code.definition -> 'ready' -> 'datasets') = 'array'
        AND code.definition -> 'ready' ->> 'split' IS NOT NULL
"""


def _flows_with_personal_splits(tx: Transaction) -> set[str]:
    """The flows whose split values may be a person's: a dataset they wait for names a field personal."""
    personal = (
        (each.flow, personal_of(tx, each.dataset_id, key_field=""))
        for each in tx.fetch_all(_Waited, _SPLIT_FLOWS_WAIT_FOR)
    )
    return {flow for flow, found in personal if found.fields or found.is_unreadable}


def _hidden_split(period: FlowPeriod) -> FlowPeriod:
    """The period with its split value, which is not empty, hidden wherever what it waits for repeats it."""
    waiting_for = [each.replace(period.split_value, HIDDEN) for each in period.waiting_for]
    return replace(period, split_value=HIDDEN, waiting_for=waiting_for)


def periods_page(store: Store, caller: Caller, flow: str | None = None, before: Key | None = None) -> PeriodsPage:
    """The periods older than `before` (else the newest), of every flow or of `flow`; for anyone who may see the overview."""
    require(store, caller, Action.SEE_OVERVIEW)
    params = {
        "flow": flow,
        "before_at": None if before is None else before.at,
        "before_id": None if before is None else before.id,
        "limit": PAGE + 1,
    }
    with store.transaction(caller.context) as tx:
        found = tx.fetch_all(FlowPeriod, _PAGE, params)
        flows = tuple(row.name for row in tx.fetch_all(_FlowName, _WAITING_FLOWS))
        hidden = _flows_with_personal_splits(tx)
    shown = tuple(_hidden_split(each) if each.flow in hidden and each.split_value else each for each in found[:PAGE])
    older = Key(shown[-1].starts_at, shown[-1].id) if len(found) > PAGE else None
    return PeriodsPage(shown, older, flows)
