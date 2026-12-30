"""An operator's actions on a task (engine-core design decision 3; #42 round 3): cancel, and retry.

They are a person's or an agent's actions, so unlike the engine's own moves they go through the
store's helpers, with their audit record, and apply only at the row version the operator read
(convention 13): a task changed since is refused as changed by someone else before its state is
looked at, so two operators' presses on one page read give the second that answer (#87). Called
by the service layer behind the pages and the API.
"""

from dataclasses import dataclass
from uuid import UUID

from fcon_server.engine.errors import StateMoveError
from fcon_server.engine.runs import finish_run, lock_run, run_held_open
from fcon_server.store.errors import ChangedBySomeoneElseError, NotFoundError
from fcon_server.store.tables import TASK
from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class _Task:
    """A task's state, kind, run, delivery, slice and row version, as an operator's action reads it."""

    state: str
    kind: str
    run_id: UUID | None
    delivery_id: UUID | None
    partition_id: UUID | None
    is_hosted: bool
    trigger: str
    row_version: int


_TASK = """
    SELECT state, kind, run_id, delivery_id, partition_id, is_hosted, trigger, row_version FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""
_OPEN_OF_DELIVERY = """
    SELECT 1 AS found FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s AND state IN ('queued', 'claimed', 'waiting')
"""
# A slice has one seal task of each kind queued or waiting at a time: a poll run's, a comparison run's
# and an event seal (index `task_seal_open_per_kind_way`, ADR 0061 point 3).
_NEXT_SEAL_OF_SLICE = """
    SELECT 1 AS found FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND kind = 'seal' AND partition_id = %(partition_id)s
        AND is_hosted = %(is_hosted)s AND (trigger = 'comparison') = %(is_comparison)s
        AND state IN ('queued', 'waiting')
"""


@dataclass(frozen=True)
class _Found:
    """A row a query found."""

    found: int


@dataclass(frozen=True)
class _Run:
    """How a run started, and its state."""

    started_by: str
    state: str


# Locked, so a day's run can't close while its seal task is requeued (design decision 5: the run
# before the task).
_LOCKED_RUN = """
    SELECT started_by, state FROM fcon.run WHERE tenant_id = %(tenant_id)s AND id = %(id)s FOR UPDATE
"""


def cancel_task(tx: Transaction, task_id: UUID, row_version: int) -> None:
    """Cancels the task `task_id` if queued or waiting; flags it, for its worker to stop, if claimed.

    A claimed task's worker sees the flag at its next renewal and ends the task as cancelled
    (`finish_cancelled`). Cancelling a run's last open plan, read or seal task finishes the run. Raises `StateMoveError` for a task that has ended, `NotFoundError` for
    none, and `ChangedBySomeoneElseError` when it is no longer at `row_version`.
    """
    task = _read_task(tx, task_id, row_version)
    if task.state == "claimed":
        tx.update(TASK, {"id": task_id}, {"is_cancel_requested": True}, row_version)
        return
    if task.state not in ("queued", "waiting"):
        raise StateMoveError(f"a {task.state} task cannot be cancelled")
    run_id = run_held_open(task.kind, task.run_id)
    if run_id is not None:
        lock_run(tx, run_id)
    tx.update(
        TASK, {"id": task_id}, {"state": "cancelled", "waiting_reason": None, "waits_for_budget": None}, row_version
    )
    if run_id is not None:
        finish_run(tx, run_id)


def retry_task(tx: Transaction, task_id: UUID, row_version: int) -> None:
    """Requeues the failed task `task_id`, with its tries afresh: a deliver task, or a seal task of a day's run still open.

    A retry by hand starts the task's tries again (the owner's answer 2 on #43, 3-Dec-2026), its
    host crashes (engine-workers, design decision 4), and its free rerun after a rejected token
    (oauth2-tokens, design decision 8).

    A failed run is final (#42 round 3 fix 5): its plan, read and seal tasks are retried by a new
    run started by hand. Raises `StateMoveError` for any other task, a deliver task whose
    delivery has an open task already (one per delivery), or a seal task whose slice has its next
    seal task of its kind queued or waiting (one of each kind per slice), `NotFoundError` for none, and
    `ChangedBySomeoneElseError` when it is no longer at `row_version`.
    """
    task = _read_task(tx, task_id, row_version)
    if task.state != "failed" or not _is_retried_by_hand(tx, task):
        raise StateMoveError(
            f"only a failed deliver task, or a failed seal task of a day's run still open, is retried: "
            f"this is a {task.state} {task.kind} task"
        )
    if task.delivery_id is not None and tx.fetch_one(_Found, _OPEN_OF_DELIVERY, {"delivery_id": task.delivery_id}):
        raise StateMoveError("the delivery has an open task already")  # a retry (the dashboard or the API) added one
    next_seal = {
        "partition_id": task.partition_id,
        "is_hosted": task.is_hosted,
        "is_comparison": task.trigger == "comparison",
    }
    if task.kind == "seal" and tx.fetch_one(_Found, _NEXT_SEAL_OF_SLICE, next_seal):
        raise StateMoveError("the slice has its next seal task queued already")  # it takes the slice's events
    tx.update(
        TASK,
        {"id": task_id},
        {
            "state": "queued",
            "tries_spent": 0,
            "claim_count": 0,
            "is_cancel_requested": False,
            "host_crash_count": 0,
            "sign_in_rerun_used": False,
            "budget_waits_without_progress": 0,  # the retry a never-progressing wait advises waits afresh
        },
        row_version,
    )


def _read_task(tx: Transaction, task_id: UUID, row_version: int) -> _Task:
    """The task `task_id`'s state, kind and run, as read at `row_version`.

    Raises `NotFoundError` when there is none, and `ChangedBySomeoneElseError` when it is at
    another version, whatever its state.
    """
    task = tx.fetch_one(_Task, _TASK, {"id": task_id})
    if task is None:
        raise NotFoundError
    if task.row_version != row_version:
        raise ChangedBySomeoneElseError
    return task


def _is_retried_by_hand(tx: Transaction, task: _Task) -> bool:
    """Whether a failed task of `task`'s kind and run is one an operator may requeue; locks its run first."""
    if task.kind == "deliver":
        return True
    if task.kind != "seal":
        return False
    run = tx.fetch_one(_Run, _LOCKED_RUN, {"id": task.run_id})
    return run is not None and run.started_by == "day" and run.state == "running"
