"""The runs, newest first, and one run with its tasks (R7.4; basic-dashboard, design decisions 2, 5 and 7).

A run's start is its `created_at`; how long it took is until its last move (`updated_at`) once
it ended, and until now while it has not. Its code version is its first task's package version,
its plan's. A task's tries are its attempts; its error is the last one an attempt gave, which for
a task retried and then done says why it was retried. A run of another tenant is not found.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import LiteralString
from uuid import UUID

from fcon_server.dashboard.paging import Key
from fcon_server.store.errors import NotFoundError
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require

PAGE = 25  # runs a page shows
STATES = ("queued", "running", "succeeded", "failed", "cancelled", "skipped")
ENDED = frozenset({"succeeded", "failed", "cancelled", "skipped"})
KINDS = ("plan", "read", "seal", "deliver")  # the order a run's tasks are grouped in


@dataclass(frozen=True)
class RunRow:
    """A run as the list and its own page show it: its flow, start, state, code version, its tasks' counts, its row version.

    `is_comparison`: a full comparison of its flow's dataset, started apart from its polls (#207).
    """

    id: UUID
    flow: str
    started_at: datetime
    updated_at: datetime
    started_by: str
    state: str
    code_version: str | None
    tasks_done: int
    tasks_failed: int
    row_version: int
    is_comparison: bool = False

    @property
    def has_ended(self) -> bool:
        """Whether the run is over: succeeded, failed, cancelled or skipped."""
        return self.state in ENDED

    def took(self, now: datetime) -> timedelta:
        """How long the run took, or has taken so far when it has not ended."""
        return (self.updated_at if self.has_ended else now) - self.started_at


@dataclass(frozen=True)
class RunsFilter:
    """What the runs are narrowed to: a flow's name and a state, each None for any."""

    flow: str | None = None
    state: str | None = None


@dataclass(frozen=True)
class RunsPage:
    """A page of runs, newest first, and the key of the next, older page; None when there is none."""

    runs: tuple[RunRow, ...]
    older: Key | None


@dataclass(frozen=True)
class TaskRow:
    """A task as a run shows it: its kind and state, what it worked on, its tries, records and last error.

    `partition` is the slice it read, sealed or delivered (its values' key), `route` a deliver
    task's route; `records` a read's records read, or a delivery's records applied; `row_version`
    the version an action on it names. A task waiting for a budget names it, and waits until its
    "not before" (call-budgets, design decision 8).
    """

    id: UUID
    run_id: UUID | None
    kind: str
    state: str
    partition: str | None
    route: str | None
    records: int | None
    tries: int
    error: str | None
    last_outcome: str | None
    row_version: int
    waits_for_budget: str | None = None
    not_before: datetime | None = None

    @property
    def is_one_line(self) -> bool:
        """Whether the task is a plan done at its first try, shown as one line."""
        return self.kind == "plan" and self.state == "done" and self.tries == 1


@dataclass(frozen=True)
class TaskGroup:
    """A run's tasks of one kind, in the order they were made."""

    kind: str
    tasks: tuple[TaskRow, ...]


@dataclass(frozen=True)
class RunDetail:
    """A run with its tasks grouped plan, read, seal, deliver; a kind with no task is left out."""

    run: RunRow
    groups: tuple[TaskGroup, ...]


_RUN_COLUMNS: LiteralString = """
    SELECT r.id, e.name AS flow, r.created_at AS started_at, r.updated_at, r.started_by, r.state,
        (SELECT t.package_version FROM fcon.task t WHERE t.tenant_id = %(tenant_id)s AND t.run_id = r.id
            ORDER BY t.created_at, t.id LIMIT 1) AS code_version,
        (SELECT count(*) FROM fcon.task t WHERE t.tenant_id = %(tenant_id)s AND t.run_id = r.id
            AND t.state = 'done') AS tasks_done,
        (SELECT count(*) FROM fcon.task t WHERE t.tenant_id = %(tenant_id)s AND t.run_id = r.id
            AND t.state = 'failed') AS tasks_failed,
        r.row_version, r.is_comparison
    FROM fcon.run r
    JOIN fcon.catalog_entry e ON e.tenant_id = %(tenant_id)s AND e.id = r.flow_id
    WHERE r.tenant_id = %(tenant_id)s
"""

_RUNS = (
    _RUN_COLUMNS
    + """
        AND (%(flow)s::text IS NULL OR e.name = %(flow)s)
        AND (%(state)s::text IS NULL OR r.state = %(state)s)
        AND (%(before_at)s::timestamptz IS NULL OR (r.created_at, r.id) < (%(before_at)s, %(before_id)s))
    ORDER BY r.created_at DESC, r.id DESC
    LIMIT %(limit)s
"""
)

_RUN = _RUN_COLUMNS + " AND r.id = %(run_id)s"

_TASK_COLUMNS: LiteralString = """
    SELECT t.id, t.run_id, t.kind, t.state, p.values_key AS partition, route.name AS route,
        coalesce(t.records_read, d.applied) AS records,
        (SELECT count(*) FROM fcon.task_attempt a WHERE a.tenant_id = %(tenant_id)s AND a.task_id = t.id) AS tries,
        (SELECT a.error_message FROM fcon.task_attempt a WHERE a.tenant_id = %(tenant_id)s AND a.task_id = t.id
            AND a.error_message IS NOT NULL ORDER BY a.attempt DESC LIMIT 1) AS error,
        (SELECT a.outcome FROM fcon.task_attempt a WHERE a.tenant_id = %(tenant_id)s AND a.task_id = t.id
            ORDER BY a.attempt DESC LIMIT 1) AS last_outcome,
        t.row_version, t.waits_for_budget, t.not_before
    FROM fcon.task t
    LEFT JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = t.delivery_id
    LEFT JOIN fcon.partition p ON p.tenant_id = %(tenant_id)s AND p.id = coalesce(t.partition_id, d.partition_id)
    LEFT JOIN fcon.catalog_entry route ON route.tenant_id = %(tenant_id)s AND route.id = d.route_id
    WHERE t.tenant_id = %(tenant_id)s
"""

_TASKS_OF_RUN = _TASK_COLUMNS + " AND t.run_id = %(run_id)s ORDER BY t.created_at, t.id"
_TASK = _TASK_COLUMNS + " AND t.id = %(task_id)s"


def runs_page(store: Store, caller: Caller, narrowed: RunsFilter, before: Key | None = None) -> RunsPage:
    """The page of runs older than `before` (else the newest), narrowed as asked; for anyone who may see runs."""
    require(store, caller, Action.SEE_RUNS)
    params = {
        "flow": narrowed.flow,
        "state": narrowed.state,
        "before_at": None if before is None else before.at,
        "before_id": None if before is None else before.id,
        "limit": PAGE + 1,
    }
    with store.transaction(caller.context) as tx:
        rows = tx.fetch_all(RunRow, _RUNS, params)
    shown = tuple(rows[:PAGE])
    older = Key(shown[-1].started_at, shown[-1].id) if len(rows) > PAGE else None
    return RunsPage(shown, older)


def run_row(tx: Transaction, run_id: UUID) -> RunRow:
    """The run `run_id` of the caller's tenant; raises `NotFoundError` when there is none."""
    found = tx.fetch_one(RunRow, _RUN, {"run_id": run_id})
    if found is None:
        raise NotFoundError
    return found


def task_row(tx: Transaction, task_id: UUID) -> TaskRow:
    """The task `task_id` of the caller's tenant; raises `NotFoundError` when there is none."""
    found = tx.fetch_one(TaskRow, _TASK, {"task_id": task_id})
    if found is None:
        raise NotFoundError
    return found


def run_detail(store: Store, caller: Caller, run_id: UUID) -> RunDetail:
    """The run `run_id` with its tasks by kind; raises `NotFoundError` when the caller's tenant has none."""
    require(store, caller, Action.SEE_RUNS)
    with store.transaction(caller.context) as tx:
        run = run_row(tx, run_id)
        tasks = tx.fetch_all(TaskRow, _TASKS_OF_RUN, {"run_id": run_id})
    groups = (TaskGroup(kind, tuple(task for task in tasks if task.kind == kind)) for kind in KINDS)
    return RunDetail(run, tuple(group for group in groups if group.tasks))


@dataclass(frozen=True)
class _Name:
    """A catalog entry's name."""

    name: str


_FLOWS = """
    SELECT name FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND kind = 'flow' ORDER BY name
"""


def flow_names(store: Store, caller: Caller) -> list[str]:
    """The names of the tenant's flows, for narrowing the runs; for anyone who may see runs."""
    require(store, caller, Action.SEE_RUNS)
    with store.transaction(caller.context) as tx:
        return [row.name for row in tx.fetch_all(_Name, _FLOWS)]
