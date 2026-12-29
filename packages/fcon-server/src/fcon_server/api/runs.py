"""Runs and their tasks, and an operator's retry (server-commands, design decisions 5 and 6).

For `fcon runs` and `fcon retry`, and the pages to come. The latest runs come newest first, of
every flow or of one, each with its failed tasks (id, kind, row version), so a retry names the row
version it read, and its tasks waiting for a budget, with the budget and until when. A retry
calls the engine's `retry_task` at that version (convention 13: changed by someone else
otherwise); in a protected environment it needs a reason, which its audit record keeps.
"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from fcon_server.api.environment import Environment, require_a_reason
from fcon_server.delivery import ledger, operating
from fcon_server.engine.errors import StateMoveError
from fcon_server.engine.operators import retry_task
from fcon_server.registry.retries import check_runs_on, task_version, version_to_run
from fcon_server.store.errors import NotFoundError
from fcon_server.store.tables import TASK
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require

LIMIT = 20  # runs listed unless told (design decision 6)
MOST = 100


@dataclass(frozen=True)
class FailedTask:
    """A failed task of a run: what a retry names."""

    id: UUID
    kind: str
    row_version: int


@dataclass(frozen=True)
class WaitingTask:
    """A task of a run waiting for a budget (call-budgets, design decision 8): which, and until when."""

    id: UUID
    kind: str
    budget: str
    until: datetime


@dataclass(frozen=True)
class ListedRun:
    """A run as the list shows it: its flow, state, how and when it started, and its failed tasks.

    A scheduled run gives the start it is for (`scheduled_at`); a skipped one why (`skip_reason`, #44);
    a running one its tasks waiting for a budget.
    """

    id: UUID
    flow: str
    state: str
    started_by: str
    created_at: datetime
    failed_tasks: tuple[FailedTask, ...]
    scheduled_at: datetime | None
    skip_reason: str | None
    waiting_tasks: tuple[WaitingTask, ...] = ()


@dataclass(frozen=True)
class ShownTask:
    """A task, its state and its row version, and its flow's name."""

    id: UUID
    kind: str
    state: str
    row_version: int
    flow: str


@dataclass(frozen=True)
class _Run:
    """A run as the list's query reads it."""

    id: UUID
    flow: str
    state: str
    started_by: str
    created_at: datetime
    scheduled_at: datetime | None
    skip_reason: str | None


@dataclass(frozen=True)
class _Waiting:
    """A task waiting for a budget and the run it is of."""

    id: UUID
    kind: str
    budget: str
    until: datetime
    run_id: UUID


@dataclass(frozen=True)
class _Failed:
    """A failed task and the run it is of."""

    id: UUID
    kind: str
    row_version: int
    run_id: UUID


_RUNS = """
    SELECT r.id, e.name AS flow, r.state, r.started_by, r.created_at, r.scheduled_at, r.skip_reason
    FROM fcon.run r
    JOIN fcon.catalog_entry e ON e.tenant_id = r.tenant_id AND e.id = r.flow_id
    WHERE r.tenant_id = %(tenant_id)s AND e.tenant_id = %(tenant_id)s
        AND (%(flow)s::text IS NULL OR e.name = %(flow)s)
    ORDER BY r.created_at DESC, r.id DESC
    LIMIT %(limit)s
"""

_FAILED = """
    SELECT id, kind, row_version, run_id FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND run_id = ANY(%(runs)s) AND state = 'failed'
    ORDER BY created_at, id
"""

_WAITING = """
    SELECT id, kind, waits_for_budget AS budget, not_before AS until, run_id FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND run_id = ANY(%(runs)s) AND state = 'waiting' AND waiting_reason = 'budget'
    ORDER BY created_at, id
"""

_TASK = """
    SELECT t.id, t.kind, t.state, t.row_version, e.name AS flow
    FROM fcon.task t
    JOIN fcon.catalog_entry e ON e.tenant_id = t.tenant_id AND e.id = t.flow_id
    WHERE t.tenant_id = %(tenant_id)s AND e.tenant_id = %(tenant_id)s AND t.id = %(id)s
"""


def latest_runs(store: Store, caller: Caller, *, flow: str | None = None, limit: int = LIMIT) -> list[ListedRun]:
    """The latest `limit` runs, newest first, of the flow named `flow` or of every flow; for anyone who may see runs."""
    require(store, caller, Action.SEE_RUNS)
    with store.transaction(caller.context) as tx:
        runs = tx.fetch_all(_Run, _RUNS, {"flow": flow, "limit": limit})
        failed = tx.fetch_all(_Failed, _FAILED, {"runs": [run.id for run in runs]})
        waiting = tx.fetch_all(_Waiting, _WAITING, {"runs": [run.id for run in runs]})
    return [
        ListedRun(
            run.id,
            run.flow,
            run.state,
            run.started_by,
            run.created_at,
            tuple(FailedTask(task.id, task.kind, task.row_version) for task in failed if task.run_id == run.id),
            run.scheduled_at,
            run.skip_reason,
            tuple(
                WaitingTask(task.id, task.kind, task.budget, task.until) for task in waiting if task.run_id == run.id
            ),
        )
        for run in runs
    ]


@dataclass(frozen=True)
class _OfDelivery:
    """The delivery a task sends, if it sends one."""

    delivery_id: UUID | None


_DELIVERY_OF = "SELECT delivery_id FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


def _refuse_if_written(tx: Transaction, task_id: UUID) -> None:
    """Raises the engine's `StateMoveError` for a deliver task whose delivery's retry the ledger refuses.

    The worker moves a retried task's failed delivery back to waiting, the same move as `fcon data
    retry`, so it is refused the same way: while a newer delivery may have written with nothing recorded.
    """
    found = tx.fetch_one(_OfDelivery, _DELIVERY_OF, {"id": task_id})
    if found is None or found.delivery_id is None:
        return
    delivery = ledger.read(tx, found.delivery_id)
    if delivery.state != "failed":  # only a failed one is moved back to waiting
        return
    try:
        operating.refuse_if_written(tx, delivery)
    except operating.OperationRefusedError as refused:
        raise StateMoveError(str(refused)) from refused


def _shown(tx: Transaction, task_id: UUID) -> ShownTask:
    """The task `task_id`; raises `NotFoundError` when the tenant has none."""
    found = tx.fetch_one(ShownTask, _TASK, {"id": task_id})
    if found is None:
        raise NotFoundError
    return found


def task(store: Store, caller: Caller, task_id: UUID) -> ShownTask:
    """The task `task_id`, for anyone who may see runs; raises `NotFoundError` when the tenant has none."""
    require(store, caller, Action.SEE_RUNS)
    with store.transaction(caller.context) as tx:
        return _shown(tx, task_id)


def retry(  # noqa: PLR0913  # who, where, which task at which version, and where it runs
    store: Store,
    caller: Caller,
    environment: Environment,
    task_id: UUID,
    row_version: int,
    *,
    on_switched_on_version: bool = False,
) -> ShownTask:
    """Requeues the failed task `task_id` at `row_version` for an operator, and gives it as it is now.

    A task of a version the registry no longer installs runs on the package's switched-on version
    when `on_switched_on_version`, its audit record showing the move (package-switch, design
    decision 6). Raises `NeedsAReasonError` in a protected environment when the caller's context
    gives no reason (audited), `NotFoundError`, `ChangedBySomeoneElseError` when the task is no
    longer at `row_version`, the engine's `StateMoveError` for a task a retry cannot requeue, and
    `NotInstalledError` for a task of a version no longer installed, unless asked to move it, and
    then when the version on lacks the flow, route or dataset it needs. A deliver task is refused
    (`StateMoveError`) while a newer delivery may have written with nothing recorded.
    """
    require(store, caller, Action.RETRY_TASKS)
    require_a_reason(store, caller, environment, (TASK, str(task_id)))
    with store.transaction(caller.context) as tx:
        found = task_version(tx, task_id)
        moved_to = None if found is None else version_to_run(found, on_switched_on_version=on_switched_on_version)
        if found is not None and moved_to is not None:
            check_runs_on(tx, task_id, found, moved_to)
        retry_task(tx, task_id, row_version)
        _refuse_if_written(tx, task_id)
        if moved_to is not None:
            tx.update(TASK, {"id": task_id}, {"package_version": moved_to}, row_version + 1)
        return _shown(tx, task_id)
