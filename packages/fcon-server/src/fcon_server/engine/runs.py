"""Runs and their states (engine-core design decisions 4 and 5; #42 round 3's run table).

A run is added once per start, by its own key (flow and time, flow and day, or a key of a
readiness firing or a run by hand); it starts at its first plan claim, finishes in the transaction
that ends its last plan, read or seal task, with its row locked before the task's, or is
cancelled; a day's run closes after its day. Every start goes through `begin_run`: the scheduler
(#44), Run now, readiness and the inbox's day's run (#209). Called too by the supervisor (#45), the
sweeper and the endings in `attempts` and `operators`.
"""

import logging
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from fcon_server.engine import ENGINE
from fcon_server.engine.errors import StateMoveError
from fcon_server.store.errors import ChangedBySomeoneElseError, NotFoundError
from fcon_server.store.tables import RUN, TASK
from fcon_server.store.transaction import Transaction

logger = logging.getLogger("fcon.engine")

# Locked before any of the run's plan, read or seal tasks ends, so two last tasks ending at once
# serialize on it and exactly one finishes the run (design decision 5).
_LOCK = "SELECT id FROM fcon.run WHERE tenant_id = %(tenant_id)s AND id = %(id)s FOR UPDATE"

# A running run (not a day's run, which waits for its close) whose plan, read and seal tasks have
# all ended: failed if one failed, else succeeded if one is done, else (all cancelled) cancelled
# (the owner's answer 1 on #43, 3-Dec-2026). Deliver tasks don't hold it open (#42 round 1 fix 3);
# a failed run is final, as only a queued or running one is changed. A queued run ends here when
# its plan task is cancelled, or fails, before the run started; only a running one wakes the next.
_FINISH = """
    WITH ended AS (
        SELECT count(*) FILTER (WHERE state NOT IN ('done', 'failed', 'cancelled')) AS open,
            count(*) FILTER (WHERE state = 'failed') AS failed,
            count(*) FILTER (WHERE state = 'done') AS done
        FROM fcon.task
        WHERE tenant_id = %(tenant_id)s AND run_id = %(id)s AND kind IN ('plan', 'read', 'seal')
    )
    UPDATE fcon.run AS run
    SET state = CASE WHEN ended.failed > 0 THEN 'failed' WHEN ended.done > 0 THEN 'succeeded' ELSE 'cancelled' END,
        updated_at = %(now)s, updated_by = %(engine)s, row_version = run.row_version + 1
    FROM ended
    WHERE run.tenant_id = %(tenant_id)s AND run.id = %(id)s AND run.state IN ('queued', 'running')
        AND run.started_by <> 'day' AND ended.open = 0
    RETURNING run.tenant_id, run.id, run.flow_id, run.state, old.state = 'running' AS was_running, run.slice,
        run.is_comparison
"""

# The plan task, waiting for its predecessor, of the oldest run of the flow, slice and kind queued behind
# the one that finished (#42 round 3, the overlap queue; a slice's runs queue apart, #94; a
# comparison's apart from the poll's, several-triggers decision 2). The subquery picks it once, before its row is
# locked, so the update checks again that it still waits: one cancelled or claimed meanwhile stays.
_WAKE_NEXT_RUN = """
    UPDATE fcon.task AS task
    SET state = 'queued', waiting_reason = NULL,
        updated_at = %(now)s, updated_by = %(engine)s, row_version = task.row_version + 1
    WHERE task.tenant_id = %(tenant_id)s AND task.state = 'waiting' AND task.waiting_reason = 'predecessor'
        AND task.id = (
        SELECT plan.id
        FROM fcon.task AS plan
        JOIN fcon.run AS run ON run.tenant_id = plan.tenant_id AND run.id = plan.run_id
        WHERE plan.tenant_id = %(tenant_id)s AND run.tenant_id = %(tenant_id)s AND run.flow_id = %(flow_id)s
            AND run.slice IS NOT DISTINCT FROM %(slice)s AND run.is_comparison = %(is_comparison)s
            AND run.state = 'queued' AND plan.kind = 'plan' AND plan.state = 'waiting'
            AND plan.waiting_reason = 'predecessor'
        ORDER BY run.created_at, run.id
        LIMIT 1
    )
"""

_NEVER_CANCELLED_BY_OVERLAP = frozenset({"readiness", "hand"})  # #42 rounds 1 to 3; a day's run never at all

# The run, locked first (design decision 5), as cancelling reads it.
_LOCKED_RUN = """
    SELECT started_by, state, flow_id, slice, is_comparison, row_version FROM fcon.run
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s
    FOR UPDATE
"""

# A run's plan, read and seal tasks still open, locked after the run, in id order.
_OPEN_TASKS = """
    SELECT id, state, row_version FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND run_id = %(id)s AND kind IN ('plan', 'read', 'seal')
        AND state IN ('queued', 'waiting', 'claimed')
    ORDER BY id
    FOR UPDATE
"""

_LOCKED_DAY_RUN = """
    SELECT day, time_zone FROM fcon.run
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND started_by = 'day' AND state = 'running'
    FOR UPDATE
"""

# A day's run with no seal task open closes (a failed one has ended): failed if a plan, read or
# seal task failed; a failed deliver task doesn't fail it (the owner's answer 3 on #43, 3-Dec-2026).
_CLOSE = """
    WITH tasks AS (
        SELECT count(*) FILTER (
                WHERE kind = 'seal' AND state NOT IN ('done', 'failed', 'cancelled')
            ) AS seals_open,
            count(*) FILTER (WHERE kind IN ('plan', 'read', 'seal') AND state = 'failed') AS failed
        FROM fcon.task
        WHERE tenant_id = %(tenant_id)s AND run_id = %(id)s
    )
    UPDATE fcon.run AS run
    SET state = CASE WHEN tasks.failed > 0 THEN 'failed' ELSE 'succeeded' END,
        updated_at = %(now)s, updated_by = %(engine)s, row_version = run.row_version + 1
    FROM tasks
    WHERE run.tenant_id = %(tenant_id)s AND run.id = %(id)s AND tasks.seals_open = 0
    RETURNING run.tenant_id, run.id, run.flow_id, run.state
"""

_START = """
    UPDATE fcon.run SET state = 'running', updated_at = %(now)s, updated_by = %(engine)s, row_version = row_version + 1
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND state = 'queued'
"""

# Held until the transaction ends: two starts of one flow at once decide in turn, and the second
# sees the first's run (convention 13; #209 candidate 7). `NO KEY UPDATE` leaves the key share an
# insert of a run or task of the flow takes free, so a worker adding tasks while it holds a run
# never waits on a start that waits for that run.
_LOCK_FLOW = "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(id)s FOR NO KEY UPDATE"

# The flow's runs of the new run's slice and kind (polls and comparisons are counted apart,
# several-triggers decision 2) still queued or running, in id order as rows are locked (convention
# 13); a day's run waits for its close, so never counts. Locked, run before task (engine design
# decision 5), so a worker's start can't move a row version between this read and the cancel
# that names it: the read waits for the start and sees its version.
_GOING = """
    SELECT id, row_version FROM fcon.run
    WHERE tenant_id = %(tenant_id)s AND flow_id = %(flow_id)s AND state IN ('queued', 'running') AND started_by <> 'day'
        AND coalesce(slice, '{}'::jsonb) = %(slice)s AND is_comparison = %(is_comparison)s
    ORDER BY id
    FOR UPDATE
"""

type StartedBy = Literal["schedule", "hand", "readiness", "backfill", "day"]


@dataclass(frozen=True)
class NewRun:
    """A run to add: its flow, how it started, and the key columns that way of starting takes.

    A scheduled run takes `scheduled_at`; a day's run `day` and the flow's `time_zone`; a
    readiness firing or a run by hand its `start_key`; a backfill none. A start the scheduler
    skips (overlap, a pause, a flow switched off, catch-up) is recorded with its `skip_reason`.
    A run of one row of the flow's table of slices names it in `slice`, by its values (#94). A
    run the dataset's comparison schedule starts `is_comparison`, keyed apart from the poll's
    scheduled runs (several-triggers, design decision 2).
    """

    flow_id: UUID
    started_by: StartedBy
    scheduled_at: datetime | None = None
    start_key: str | None = None
    day: date | None = None
    time_zone: str | None = None
    skip_reason: str | None = None
    slice: dict[str, str] | None = None
    is_comparison: bool = False


@dataclass(frozen=True)
class Started:
    """A run `begin_run` added: its id, why it was skipped (None: it wasn't), and whether its plan waits behind a run still going."""

    id: UUID
    skip_reason: str | None
    waits: bool


@dataclass(frozen=True)
class _Going:
    """A run of the flow still queued or running, as starting a new one reads it."""

    id: UUID
    row_version: int


def begin_run(tx: Transaction, run: NewRun, overlap: str = "queue") -> Started | None:
    """The one way a run starts (#209 candidate 7): locks its flow, decides against its runs still going, adds it.

    The flow's row is held until the transaction ends, so the schedule, Run now and readiness
    starting one flow at once decide in turn, the second seeing the first's run. A run still going
    of the same slice and kind makes the new one wait behind it (`queue`), skipped (`skip`), or
    cancelled first (`cancel`; a run by hand or readiness refuses, so the new one waits). A start
    already skipped looks at nothing. A day's run never waits nor counts, and its key makes it
    once, so it takes no lock: reads and seals holding another run add it (design decision 2).
    Gives None when the run's start has a run already.
    """
    going: list[_Going] = []
    if run.started_by != "day":
        tx.execute(_LOCK_FLOW, {"id": run.flow_id})
        of = {"flow_id": run.flow_id, "slice": Jsonb(run.slice or {}), "is_comparison": run.is_comparison}
        going = [] if run.skip_reason is not None else tx.fetch_all(_Going, _GOING, of)
    if going and overlap == "skip":
        run = replace(run, skip_reason="previous run still going")
    run_id = add_run(tx, run)
    if run_id is None:
        return None
    waits = run.skip_reason is None and bool(going) and not (overlap == "cancel" and _cancelled_all(tx, going))
    return Started(run_id, run.skip_reason, waits)


def _cancelled_all(tx: Transaction, going: list[_Going]) -> bool:
    """Cancels each run still going (overlap `cancel`); False when one, started by hand or readiness, can't be."""
    cancelled_all = True
    for run in going:
        try:
            cancel_run(tx, run.id, run.row_version, by_overlap=True)
        except StateMoveError:
            cancelled_all = False
    return cancelled_all


def add_run(tx: Transaction, run: NewRun) -> UUID | None:
    """Adds `run`; gives its id, or None when its start has a run already.

    A run is added queued; a skipped one skipped, with no tasks; a day's run running, since it
    has no plan to start it (#42 round 3).

    A run by hand is a person's or an agent's action, with its audit record; every other start
    is the engine's own work, without one (ADR 0030).
    """
    values = {
        "flow_id": run.flow_id,
        "started_by": run.started_by,
        "state": _first_state(run),
        "skip_reason": run.skip_reason,
        "scheduled_at": run.scheduled_at,
        "start_key": run.start_key,
        "day": run.day,
        "time_zone": run.time_zone,
        "slice": None if run.slice is None else Jsonb(run.slice),
        "is_comparison": run.is_comparison,
    }
    key = tx.insert_if_absent(RUN, values) if run.started_by == "hand" else tx.insert_engine_work(RUN, values)
    return None if key is None else UUID(str(key["id"]))


@dataclass(frozen=True)
class _Finished:
    """A run as its finishing gives it back, for the log line."""

    tenant_id: str
    id: UUID
    flow_id: UUID
    state: str


@dataclass(frozen=True)
class _Ended(_Finished):
    """A run as `finish_run` gives it back: also whether it was running, so it wakes the run queued behind it."""

    was_running: bool
    slice: dict[str, str] | None
    is_comparison: bool


@dataclass(frozen=True)
class _LockedRun:
    """A run as cancelling reads it: how it started, its state, its flow, slice and kind, and its row version."""

    started_by: str
    state: str
    flow_id: UUID
    slice: dict[str, str] | None
    is_comparison: bool
    row_version: int


@dataclass(frozen=True)
class _DayRun:
    """A running day's run, as closing reads it: its day, in its flow's time zone."""

    day: date
    time_zone: str


@dataclass(frozen=True)
class _OpenTask:
    """One of a run's open tasks, at the version it is cancelled at."""

    id: UUID
    state: str
    row_version: int


def run_held_open(kind: str, run_id: UUID | None) -> UUID | None:
    """The run a task of `kind` holds open, or None: a plan, read or seal task holds its run; a deliver task none."""
    return None if kind == "deliver" else run_id


def lock_run(tx: Transaction, run_id: UUID) -> None:
    """Locks the run `run_id`'s row, before any of its tasks is changed (design decision 5: the run before the task)."""
    tx.execute(_LOCK, {"id": run_id})


def finish_run(tx: Transaction, run_id: UUID) -> None:
    """Finishes the run `run_id` if its plan, read and seal tasks have all ended, and logs it.

    Called, with the run locked by `lock_run`, in the transaction that ends one of those tasks.
    A run that finishes wakes the next run of its flow queued behind it.
    """
    finished = tx.fetch_one(_Ended, _FINISH, {"id": run_id, "now": tx.now(), "engine": ENGINE})
    if finished is None:
        return
    _log_finished(finished)
    if finished.was_running:
        _wake_next_run(tx, finished.flow_id, finished.slice, is_comparison=finished.is_comparison)


def _log_finished(run: _Finished) -> None:
    """Logs the run that finished: its tenant, id, flow and state (design, supporting choices: logs)."""
    logger.info("tenant %s: run %s of flow %s %s", run.tenant_id, run.id, run.flow_id, run.state)


def _wake_next_run(tx: Transaction, flow_id: UUID, slice_: dict[str, str] | None, *, is_comparison: bool) -> None:
    """Wakes the plan task of the oldest run of the flow, slice and kind queued behind one that ended (the overlap queue)."""
    params = {
        "flow_id": flow_id,
        "slice": None if slice_ is None else Jsonb(slice_),
        "is_comparison": is_comparison,
        "now": tx.now(),
        "engine": ENGINE,
    }
    tx.execute(_WAKE_NEXT_RUN, params)


def _first_state(run: NewRun) -> str:
    """The state `run` is added in."""
    if run.skip_reason is not None:
        return "skipped"
    return "running" if run.started_by == "day" else "queued"


def start_run(tx: Transaction, run_id: UUID) -> None:
    """Moves the run `run_id` from queued to running, at its first plan claim; a run in any other state is left as it is.

    The supervisor (#45) calls it after claiming a plan task, in a transaction of the claimed
    task's tenant (design decision 2), so the run's row is locked here on its own, never after
    the task's (design decision 5). The engine's own move: no audit record (ADR 0030).
    """
    tx.execute(_START, {"id": run_id, "now": tx.now(), "engine": ENGINE})


def cancel_run(tx: Transaction, run_id: UUID, row_version: int, *, by_overlap: bool = False) -> None:
    """Cancels the queued or running run `run_id`, with its plan, read and seal tasks; its deliver tasks go on.

    An operator's action, or the scheduler's when a new run cancels an overlapping one
    (`by_overlap`): through the store's helpers, with their audit record, at the run's
    `row_version` (design decision 3). Queued and waiting tasks are cancelled at once; a claimed
    one is flagged, for its worker to stop. A running run cancelled wakes the run queued behind it.

    Raises `StateMoveError` for a run that has ended, for a day's run (never cancelled: switching
    its flow off ends its stream; the owner's answer 4 on #43), or, by overlap, for a readiness or
    hand-started run (#42 round 3); `NotFoundError` for none; and
    `ChangedBySomeoneElseError` when the run is no longer at `row_version`, before its state is
    looked at (#87).
    """
    run = tx.fetch_one(_LockedRun, _LOCKED_RUN, {"id": run_id})
    if run is None:
        raise NotFoundError
    if run.row_version != row_version:
        raise ChangedBySomeoneElseError
    if run.state not in ("queued", "running"):
        raise StateMoveError(f"a {run.state} run cannot be cancelled")
    if run.started_by == "day":
        raise StateMoveError("a day's run is never cancelled: switching its flow off ends its stream")
    if by_overlap and run.started_by in _NEVER_CANCELLED_BY_OVERLAP:
        raise StateMoveError(f"a run started by {run.started_by} is never cancelled by an overlapping run")
    tx.update(RUN, {"id": run_id}, {"state": "cancelled"}, row_version)
    for task in tx.fetch_all(_OpenTask, _OPEN_TASKS, {"id": run_id}):
        values = (
            {"is_cancel_requested": True}
            if task.state == "claimed"
            else {"state": "cancelled", "waiting_reason": None, "waits_for_budget": None}
        )
        tx.update(TASK, {"id": task.id}, values, task.row_version)
    if run.state == "running":
        _wake_next_run(tx, run.flow_id, run.slice, is_comparison=run.is_comparison)


def close_day_run(tx: Transaction, run_id: UUID) -> None:
    """Closes the day's run `run_id` once its day has ended in its time zone and none of its seal tasks is open.

    It closes failed if a plan, read or seal task failed, succeeded otherwise (the owner's answer 3
    on #43, 3-Dec-2026); the
    application's clock decides the day (design decision 7). A run that isn't a running day's
    run, or isn't due, is left as it is, so the sweeper (8.3) may call it again. The engine's own
    move: no audit record (ADR 0030).
    """
    run = tx.fetch_one(_DayRun, _LOCKED_DAY_RUN, {"id": run_id})
    if run is None or tx.now().astimezone(ZoneInfo(run.time_zone)).date() <= run.day:
        return
    closed = tx.fetch_one(_Finished, _CLOSE, {"id": run_id, "now": tx.now(), "engine": ENGINE})
    if closed is not None:
        _log_finished(closed)
