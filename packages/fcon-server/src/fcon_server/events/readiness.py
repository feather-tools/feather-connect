"""Checking readiness on the scheduler leader's tick, and firing a ready period (events-and-readiness, decisions 6 and 7).

`check_readiness` scans every tenant's flows that wait for their data (`readiness_flows`, the one
way across tenants), reads each flow's facts in its tenant (`readiness_facts`), and decides each
period to check by the rules (`readiness_rules.decide`). Each period's outcome is written in a
transaction of its own that first checks the leader's term, at the row version read: the period
row made or moved, and, when it fires, a run `started_by='readiness'` with its start key and its
plan task, in that same transaction, so a period fires exactly once (HC-16). Period rows are the
engine's own work, written without an audit record (ADR 0030); its log names flows and periods,
never data.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from psycopg.types.json import Jsonb

from fcon_server.catalog.known_settings import NONE, Kind, setting_named
from fcon_server.engine.leader import LostLeadershipError, check_term
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.events.readiness_facts import FlowFacts, Key, PeriodRow, WaitingFlow, read_facts
from fcon_server.events.readiness_rules import (
    Check,
    Outcome,
    Standing,
    decide,
    held_by_interval,
    interval_text,
    is_late,
    is_read_through,
    waiting_text,
)
from fcon_server.store.context import Context, bind
from fcon_server.store.tables import READINESS_PERIOD
from fcon_server.store.transaction import Store, Transaction

logger = logging.getLogger("fcon.readiness")


class _PeriodMovedError(Exception):
    """The period, or its firing's run, changed since it was read: the transaction is rolled back, the next tick decides."""


def check_readiness(
    store: Store, scheduler: Context, term: int, *, should_stop: Callable[[], bool] = lambda: False
) -> None:
    """Checks every tenant's flows that wait for their data, in the leader's `term`, and fires each ready period.

    The scan runs in `scheduler`, each flow in it with the flow's tenant, bound for the log. A flow
    that fails in any way is logged and left for the next tick; `should_stop` is asked before each. Raises
    `LostLeadershipError` once another server leads: nothing more is written.
    """
    with store.transaction(scheduler) as tx:
        flows = tx.fetch_across_tenants(WaitingFlow, "readiness_flows")
    for flow in flows:
        if should_stop():
            return
        context = replace(scheduler, tenant_id=flow.tenant_id)
        with bind(context):
            try:
                _check_flow(store, context, term, flow)
            except LostLeadershipError:
                raise
            except Exception:
                logger.exception(
                    "tenant %s: flow %s: readiness not checked, tried again next tick", flow.tenant_id, flow.name
                )


def _check_flow(store: Store, context: Context, term: int, flow: WaitingFlow) -> None:
    """Checks each period of one flow, each written in a transaction of its own.

    Oldest first, but a period trying again after a failed run comes after those that have not,
    so one whose run keeps failing never holds the others back by the interval (#37 adversarial A6);
    those trying again take turns, the one fired longest ago first (#37 adversarial B1).
    """
    with store.transaction(context) as tx:
        facts = read_facts(tx, flow, tx.now())
    for key in sorted(facts.periods_to_check(), key=lambda key: _turn(facts.rows.get(key), facts.now)):
        row = facts.rows.get(key)
        outcome = decide(_standing(row), _check(facts, key, row))
        if row is not None and _unchanged(row, outcome):
            continue
        try:
            with store.transaction(context) as tx:
                check_term(tx, term)
                _write(tx, facts, key, row, outcome)
        except _PeriodMovedError:
            logger.info("%s: period %s changed while checked; decided again next tick", flow.name, _named(key))
            continue
        if outcome.fires:
            facts.last_fired_at = facts.now


def _turn(row: PeriodRow | None, now: datetime) -> tuple[bool, datetime]:
    """Where the period comes in the check: after those not trying again, if it is; then by its last firing."""
    if row is None or row.tries == 0 or row.fired_at is None:
        return False, now
    return True, row.fired_at


def _named(key: Key) -> str:
    """A period as a log line names it: its start, and its split value when it has one."""
    starts_at, split_value = key
    return starts_at.isoformat() + (f" ({split_value})" if split_value else "")


def _standing(row: PeriodRow | None) -> Standing:
    """The period as its row stands, or a new one."""
    if row is None:
        return Standing()
    return Standing(
        row.state, row.is_closed, tuple(row.waiting_for), row.firing, row.tries, row.run_ended_badly, row.run_going
    )


def _check(facts: FlowFacts, key: Key, row: PeriodRow | None) -> Check:
    """What the facts say of the period: what is not through, its flow's switch, its late data, the interval."""
    period = facts.period(key[0])
    flow = facts.flow
    seen = [(waited, facts.seen(waited, key)) for waited in facts.waited]
    waiting = tuple(
        waiting_text(waited)
        for waited, each in seen
        if not is_read_through(waited, each, period, facts.now, flow.quiet)
    )
    blocking = tuple(each for each in (flow.missing_row(key[1]), _paused(flow, facts.now)) if each is not None)
    fired_at = None if row is None else row.fired_at
    late = () if fired_at is None else tuple(w.late_data for w, each in seen if is_late(each, fired_at=fired_at))
    intervals = [waited.interval for waited in facts.waited]
    held = interval_text(intervals) if held_by_interval(facts.last_fired_at, intervals, facts.now) else None
    return Check(waiting, flow.setting("on") == "on", late, held, blocking)


def _paused(flow: WaitingFlow, now: datetime) -> str | None:
    """What a period waits for while its flow's timed pause lasts, as the scheduler reads the pause; else None.

    A pause that can't be read raises `ValueError`: the flow is left for the next tick (#37 adversarial B6).
    """
    until = flow.setting("paused-until")
    if until == NONE or datetime.fromisoformat(until) <= now:
        return None
    return f"flow paused until {until}"


def _unchanged(row: PeriodRow, outcome: Outcome) -> bool:
    """Whether the outcome leaves the row as it is."""
    now = (outcome.state, list(outcome.waiting_for), outcome.firing, outcome.tries)
    return not outcome.fires and now == (row.state, row.waiting_for, row.firing, row.tries)


# The engine's own move of a period, at the row version read (convention 13).
_MOVE = """
    UPDATE fcon.readiness_period
    SET state = %(state)s, waiting_for = %(waiting_for)s, firing = %(firing)s, tries = %(tries)s,
        run_id = coalesce(%(run_id)s, run_id), fired_at = coalesce(%(fired_at)s, fired_at),
        updated_at = %(stamped_at)s, updated_by = %(stamped_by)s, row_version = row_version + 1
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND row_version = %(row_version)s
    RETURNING id
"""


def _write(tx: Transaction, facts: FlowFacts, key: Key, row: PeriodRow | None, outcome: Outcome) -> None:
    """Writes the outcome: the period's row made or moved, and its run and plan task when it fires.

    Raises `_PeriodMovedError` when the row changed since it was read, or its run's start key is
    taken already: everything rolls back.
    """
    period_id, row_version = (row.id, row.row_version) if row is not None else _made(tx, facts, key)
    run_id = _fire(tx, facts, key, outcome) if outcome.fires else None
    values = {
        "id": period_id,
        "row_version": row_version,
        "state": outcome.state,
        "waiting_for": Jsonb(list(outcome.waiting_for)),
        "firing": outcome.firing,
        "tries": outcome.tries,
        "run_id": run_id,
        "fired_at": facts.now if outcome.fires else None,
    }
    if tx.fetch_one(_Moved, _MOVE, values | tx.stamp()) is None:
        raise _PeriodMovedError
    if outcome.state == "warned":
        logger.warning("%s: period %s has late data; the flow is not run again", facts.flow.name, _named(key))


@dataclass(frozen=True)
class _Moved:
    """A period moved, as its update gives it back."""

    id: UUID


def _made(tx: Transaction, facts: FlowFacts, key: Key) -> tuple[UUID, int]:
    """Makes the period's row, waiting, the first time it is checked; gives its id and row version.

    Raises `_PeriodMovedError` when another check made it meanwhile.
    """
    starts_at, split_value = key
    values = {
        "flow_id": facts.flow.flow_id,
        "starts_at": starts_at,
        "ends_at": facts.period(starts_at).ends_at,
        "split_value": split_value,
        "state": "waiting",
    }
    made = tx.insert_engine_work(READINESS_PERIOD, values)
    if made is None:
        raise _PeriodMovedError
    return UUID(str(made["id"])), 1


@dataclass(frozen=True)
class _Going:
    """A run of the flow still queued or running."""

    id: UUID


# The flow's runs of the slice still queued or running (a day's run waits for its close, so never counts).
_GOING = """
    SELECT id FROM fcon.run
    WHERE tenant_id = %(tenant_id)s AND flow_id = %(flow_id)s AND state IN ('queued', 'running') AND started_by <> 'day'
        AND coalesce(slice, '{}'::jsonb) = %(slice)s
"""


# The flow's row, held until the transaction ends, as a start by hand holds it (`dashboard.actions`): two
# starts of one flow see each other's run before deciding whether to queue behind it (#37 review C13).
_LOCK_FLOW = "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(id)s FOR UPDATE"


@dataclass(frozen=True)
class _FlowNow:
    """The flow as it is once locked: its package's version in the code, and its `on` in force (None: the default)."""

    package_version: str
    on: str | None


# Read after the lock, so a switch or a deployment committed since the check's read is seen (#37 review F11).
_FLOW_NOW = """
    SELECT version.version AS package_version,
        coalesce(setting.value, code.definition -> 'settings' ->> 'on') AS on
    FROM fcon.catalog_entry AS flow
    JOIN fcon.package_version AS version
        ON version.tenant_id = %(tenant_id)s AND version.id = flow.package_version_id
    JOIN fcon.catalog_definition AS code
        ON code.tenant_id = %(tenant_id)s AND code.package_version_id = flow.package_version_id
            AND code.entry_id = flow.id
    LEFT JOIN fcon.operator_setting AS setting
        ON setting.tenant_id = %(tenant_id)s AND setting.entry_id = flow.id AND setting.setting = 'on'
            AND setting.value IS NOT NULL
    WHERE flow.tenant_id = %(tenant_id)s AND flow.id = %(id)s AND flow.is_in_code
"""


def _still_as_read(tx: Transaction, flow: WaitingFlow) -> bool:
    """Whether the locked flow is still in the code at the version read, and still switched on."""
    now = tx.fetch_one(_FlowNow, _FLOW_NOW, {"id": flow.flow_id})
    switch = None if now is None else now.on or setting_named(Kind.FLOW, "on").default
    return now is not None and now.package_version == flow.package_version and switch == "on"


def start_key(starts_at: datetime, split_value: str, firing: int, tries: int) -> str:
    """A firing's run key: `<period start>|<split value>|<firing>|<try>` (decision 7)."""
    return f"{starts_at.isoformat()}|{split_value}|{firing}|{tries}"


def _fire(tx: Transaction, facts: FlowFacts, key: Key, outcome: Outcome) -> UUID:
    """Adds the firing's run and its plan task, queued behind a run of the flow still going; gives the run's id.

    The flow's row is locked first, so a start by hand at the same time is seen, or sees this one.

    Raises `_PeriodMovedError` when the run's key is taken already, or the flow was switched off or
    deployed again since its facts were read.
    """
    flow = facts.flow
    starts_at, split_value = key
    slice_ = flow.run_slice(split_value)
    run = NewRun(
        flow.flow_id,
        "readiness",
        start_key=start_key(starts_at, split_value, outcome.firing, outcome.tries),
        slice=slice_,
    )
    tx.execute(_LOCK_FLOW, {"id": flow.flow_id})
    if not _still_as_read(tx, flow):
        raise _PeriodMovedError
    going = tx.fetch_all(_Going, _GOING, {"flow_id": flow.flow_id, "slice": Jsonb(slice_ or {})})
    run_id = add_run(tx, run)
    if run_id is None:
        raise _PeriodMovedError
    waiting = "predecessor" if going else None
    add_task(tx, NewTask("plan", flow.flow_id, flow.package_version, run_id=run_id, waiting_reason=waiting))
    behind = " behind a run still going" if going else ""
    logger.info("%s: period %s fired (firing %d)%s", flow.name, _named(key), outcome.firing, behind)
    return run_id
