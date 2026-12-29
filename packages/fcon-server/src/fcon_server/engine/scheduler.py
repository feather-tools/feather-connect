"""The scheduler's tick (scheduler design decisions 4 to 6): each scheduled flow's due starts, each decided and recorded.

The leader (`fcon_server.engine.leader`) ticks every few seconds. A tick reads every tenant's
schedule entries (one per flow, or one per row of a flow over a table of slices, #94; and one more
for a flow whose dataset declares a full comparison, its runs marked as comparisons and counted
apart from the poll's, several-triggers decision 2) through the
store's one way across tenants, then, for each entry, works out its due starts: those after its
latest scheduled run (of its slice, for a row's entry),
or after one minute ago for a flow with none, up to now by the application's clock. Each start
is decided in a transaction of its own, in the entry's tenant, that first checks the leader's
term, so a leader whose term has passed writes nothing. A start is skipped, with its reason, or
queued with its plan task, waiting behind the run before it when it has to. The engine's own
work: no audit record (ADR 0030); one log line under `fcon.scheduler` per start.
"""

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from uuid import UUID

from psycopg.types.json import Jsonb

from fcon_server.catalog.known_settings import NONE, Kind, setting_named
from fcon_server.engine.errors import StateMoveError
from fcon_server.engine.leader import LostLeadershipError, check_term
from fcon_server.engine.runs import NewRun, add_run, cancel_run
from fcon_server.engine.schedules import UnreadableScheduleError, starts_between
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store, Transaction

logger = logging.getLogger("fcon.scheduler")

CATCH_UP_CAP = 1000  # `catch-up: each` runs at most the newest 1,000 missed starts (#42 round 1)
LATE_AFTER = timedelta(minutes=1)  # a start reached later than this after its time was missed
FIRST_LOOK_BACK = timedelta(minutes=1)  # a flow with no scheduled run yet starts from this long ago
STARTS_PER_TICK = 1000  # a flow back after months catches up over several ticks, never starving the others


@dataclass(frozen=True)
class ScheduleEntry:
    """A flow on the timetable: its tenant, its package version in the catalog, and its chosen settings.

    `chosen` holds the code's values with the operator's over them; a setting neither gives is
    the product's default (`setting`). A row's entry names its `slice` by its values; its own
    schedule, when it has one, is in `chosen`. A comparison entry (`is_comparison`) starts its
    dataset's full comparisons: its schedule in `chosen` is the dataset's comparison schedule in
    force (several-triggers, design decision 2).
    """

    tenant_id: str
    flow_id: UUID
    package_version: str
    chosen: dict[str, str]
    slice: dict[str, str] | None = None
    is_comparison: bool = False

    def setting(self, name: str) -> str:
        """The value in force of the flow's setting `name`."""
        return self.chosen.get(name, setting_named(Kind.FLOW, name).default)


@dataclass(frozen=True)
class _Start:
    """One due start: its time, and whether it was missed, the newest missed, or missed past the catch-up cap."""

    at: datetime
    is_late: bool = False
    is_newest_late: bool = False
    is_over_cap: bool = False


@dataclass(frozen=True)
class _Latest:
    """A flow's latest scheduled start, as resuming reads it."""

    scheduled_at: datetime | None


@dataclass(frozen=True)
class _Going:
    """A run of the flow still queued or running, as overlapping reads it."""

    id: UUID
    row_version: int


# The time of the flow's latest scheduled run of the entry's slice (none: `{}`) and kind, a
# comparison or a poll, whatever its state: where its timetable resumes.
_LATEST = """
    SELECT max(scheduled_at) AS scheduled_at FROM fcon.run
    WHERE tenant_id = %(tenant_id)s AND flow_id = %(flow_id)s AND started_by = 'schedule'
        AND coalesce(slice, '{}'::jsonb) = %(slice)s AND is_comparison = %(is_comparison)s
"""

# The flow's runs of the entry's slice and kind (polls and comparisons are counted apart) still queued or running, in id order as rows are locked (convention 13); a day's run waits for its close, so never counts.
# Locked, run before task (engine design decision 5), so a worker's start can't move a row version
# between this read and the cancel that names it: the read waits for the start and sees its version.
_GOING = """
    SELECT id, row_version FROM fcon.run
    WHERE tenant_id = %(tenant_id)s AND flow_id = %(flow_id)s AND state IN ('queued', 'running') AND started_by <> 'day'
        AND coalesce(slice, '{}'::jsonb) = %(slice)s AND is_comparison = %(is_comparison)s
    ORDER BY id
    FOR UPDATE
"""


def scheduled_entries(tx: Transaction) -> list[ScheduleEntry]:
    """Every tenant's flows in the code whose schedule in force is set, by tenant then flow; never one that waits for its data."""
    return tx.fetch_across_tenants(ScheduleEntry, "scheduled_flows")


def tick(  # noqa: PLR0913  # keyword-only numbers with defaults: tests name the one they change
    store: Store,
    scheduler: Context,
    term: int,
    *,
    catch_up_cap: int = CATCH_UP_CAP,
    starts_per_tick: int = STARTS_PER_TICK,
    should_stop: Callable[[], bool] = lambda: False,
) -> None:
    """Decides and records the due starts of every scheduled flow, in the leader's `term`.

    `scheduler` is the loop's context: the scan runs in it, and each start in it with the entry's
    tenant. At most `starts_per_tick` starts of one flow, oldest first: the next tick carries on
    from the last one made. An entry that fails in any way (a schedule, time zone or pause that
    can't be read, the store, a bug) is logged and left for the next tick. `should_stop` is asked
    before each entry, so a server stopping doesn't wait for the whole tick. Raises
    `LostLeadershipError` once another server has taken over: nothing more is written.
    """
    with store.transaction(scheduler) as tx:
        now = tx.now()
        entries = scheduled_entries(tx)
    for entry in entries:
        if should_stop():
            return
        context = replace(scheduler, tenant_id=entry.tenant_id)
        named = _named(entry)
        try:
            for start in _due_starts(store, context, entry, now, catch_up_cap, starts_per_tick):
                with store.transaction(context) as tx:
                    check_term(tx, term)
                    _decide(tx, entry, start)
        except LostLeadershipError:
            raise
        except UnreadableScheduleError as err:
            logger.warning("%s: schedule cannot be read, skipped: %s", named, err)
        except Exception:
            logger.exception("%s: not scheduled, tried again next tick", named)


def _named(entry: ScheduleEntry) -> str:
    """The entry as a log line names it: its tenant, its flow, and its slice when it has one, or that it is a comparison."""
    named = f"tenant {entry.tenant_id}: flow {entry.flow_id}"
    if entry.is_comparison:
        return f"{named}: comparison"
    return named if entry.slice is None else f"{named}: slice {json.dumps(entry.slice)}"


def _of(entry: ScheduleEntry) -> dict[str, object]:
    """The parameters naming the entry's flow, slice and kind, for `_LATEST` and `_GOING`."""
    return {"flow_id": entry.flow_id, "slice": Jsonb(entry.slice or {}), "is_comparison": entry.is_comparison}


def _due_starts(  # noqa: PLR0913  # the entry and the tick's numbers
    store: Store, context: Context, entry: ScheduleEntry, now: datetime, cap: int, most: int
) -> list[_Start]:
    """The entry's first `most` starts after its latest scheduled run (or one minute ago) up to `now`.

    Each is judged against all the due starts, not only those taken this tick, so the newest
    missed start, and the catch-up cap, are the same whichever tick reaches them. Raises
    `UnreadableScheduleError` for a schedule, a time zone or a pause's end that can't be read.
    """
    _paused_until(entry)
    with store.transaction(context) as tx:
        latest = tx.fetch_one(_Latest, _LATEST, _of(entry))
    after = latest.scheduled_at if latest is not None and latest.scheduled_at is not None else now - FIRST_LOOK_BACK
    first: list[datetime] = []
    late = 0
    for at in starts_between(entry.setting("schedule"), entry.setting("time-zone"), after, now):
        if len(first) < most:
            first.append(at)
        if now - at > LATE_AFTER:
            late += 1
    return [
        _Start(at, is_late=index < late, is_newest_late=index == late - 1, is_over_cap=index < late - cap)
        for index, at in enumerate(first)
    ]


def _paused_until(entry: ScheduleEntry) -> datetime | None:
    """The end of the flow's pause, or None; raises `UnreadableScheduleError` for one that can't be read."""
    text = entry.setting("paused-until")
    if text == NONE:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        raise UnreadableScheduleError(f"paused until {text!r}") from None


def _skip_reason(entry: ScheduleEntry, start: _Start) -> str | None:
    """Why the start is skipped by the flow's switch, pause or catch-up (the decision table's first rows), or None."""
    paused_until = _paused_until(entry)
    catch_up = entry.setting("catch-up")
    if entry.setting("on") != "on":
        return "flow switched off"
    if paused_until is not None and paused_until > start.at:
        return "paused"
    if start.is_late and catch_up == "none":
        return "missed while down"
    if start.is_late and catch_up == "latest" and not start.is_newest_late:
        return "caught up as one run"
    if start.is_over_cap and catch_up == "each":
        return "over the catch-up cap"
    return None


def _decide(tx: Transaction, entry: ScheduleEntry, start: _Start) -> None:
    """Records the start as skipped, or queued with its plan task, as the decision table says; logs it.

    A start that has a run already, made by this leader or the one before, is left alone.
    """
    reason = _skip_reason(entry, start)
    going = [] if reason is not None else tx.fetch_all(_Going, _GOING, _of(entry))
    # `catch-up: each` never skips a missed start for an overlap: each queues behind the one before (decision 6).
    overlap = "queue" if start.is_late and entry.setting("catch-up") == "each" else entry.setting("overlap")
    if going and overlap == "skip":
        reason = "previous run still going"
    run = NewRun(
        entry.flow_id,
        "schedule",
        scheduled_at=start.at,
        skip_reason=reason,
        slice=entry.slice,
        is_comparison=entry.is_comparison,
    )
    run_id = add_run(tx, run)
    if run_id is None:  # the leader before this one made it, between its last write and the handover
        return
    named = f"{_named(entry)}: start at {start.at.isoformat()}"
    if reason is not None:
        logger.info("%s skipped: %s", named, reason)
        return
    must_wait = bool(going) and not (overlap == "cancel" and _cancelled_all(tx, going))
    waiting = "predecessor" if must_wait else None
    trigger = "comparison" if entry.is_comparison else "poll"  # claimed and counted as its own trigger's (ADR 0056)
    add_task(
        tx,
        NewTask("plan", entry.flow_id, entry.package_version, run_id=run_id, waiting_reason=waiting, trigger=trigger),
    )
    logger.info("%s queued%s", named, " behind the run before it" if must_wait else "")


def _cancelled_all(tx: Transaction, going: list[_Going]) -> bool:
    """Cancels each run still going (overlap `cancel`); False when one, started by hand or readiness, can't be."""
    cancelled_all = True
    for run in going:
        try:
            cancel_run(tx, run.id, run.row_version, by_overlap=True)
        except StateMoveError:
            cancelled_all = False
    return cancelled_all
