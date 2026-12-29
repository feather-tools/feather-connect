"""Adding tasks (engine-core design decision 4): one table for the four kinds, each kept once by its unique index.

A task is added queued, its "not before" the database's clock (ADR 0029); a plan, read or seal
task only to a run still queued or running, whose row it locks first (design decision 5). Called
by the scheduler (#44), by a plan or a seal task's effect, and by the ledger (#36).
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from fcon_server.engine.errors import StateMoveError
from fcon_server.engine.runs import run_held_open
from fcon_server.engine.triggers import Trigger
from fcon_server.engine.waits import WaitingReason
from fcon_server.store.errors import StoreError
from fcon_server.store.tables import TASK
from fcon_server.store.transaction import Transaction

type TaskKind = Literal["plan", "read", "seal", "deliver"]
type Priority = Literal["high", "normal", "low"]


@dataclass(frozen=True)
class NewTask:
    """A task to add: its kind, its flow and package version, and the references its kind takes.

    A plan takes its run only; a read its run, and a partition or a poll's `interval_at`; a seal
    its run and partition; a deliver its delivery, and its run when it has one. A seal of a pushed
    slice `is_hosted`: it runs in its package's host (events-and-readiness, decision 3). `delay`
    puts its "not before" that long after the database's clock, so a few seconds of events seal
    together (decision 2). `trigger` is what started the work, which says when a flow runs it (ADR 0056).
    """

    kind: TaskKind
    flow_id: UUID
    package_version: str
    run_id: UUID | None = None
    partition_id: UUID | None = None
    delivery_id: UUID | None = None
    interval_at: datetime | None = None
    priority: Priority = "normal"
    waiting_reason: WaitingReason | None = None
    is_hosted: bool = False
    delay: timedelta = timedelta(0)
    trigger: Trigger = "poll"


@dataclass(frozen=True)
class _TaskId:
    """A task's id, as a query gives it."""

    id: UUID


@dataclass(frozen=True)
class _RunState:
    """A run's state, as adding a task to it reads it."""

    state: str


# Locked FOR UPDATE, as every ending and `cancel_run` lock it, so a task can't be added while the
# run is cancelled, finished or closed, and the plan's effect, which adds reads and then finishes
# the plan in one transaction, takes the same lock twice rather than upgrading one.
_LOCKED_RUN = "SELECT state FROM fcon.run WHERE tenant_id = %(tenant_id)s AND id = %(id)s FOR UPDATE"

# Run in the transaction that added the task, so its "not before" is the database's clock plus
# the delay (ADR 0029) from the start.
_DELAY = """
    UPDATE fcon.task SET not_before = statement_timestamp() + %(delay)s
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""

# The slice's open seal task of a kind: a poll run's, a comparison run's, or an event seal
# (newest-version-wins, decision 5; ADR 0061 point 3).
_OPEN_SEAL_TASK = """
    SELECT id FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND kind = 'seal' AND partition_id = %(partition_id)s
        AND is_hosted = %(is_hosted)s AND (trigger = 'comparison') = %(is_comparison)s
        AND state IN ('queued', 'waiting')
"""


def add_task(tx: Transaction, task: NewTask) -> UUID | None:
    """Adds `task`, queued, or waiting when it has a waiting reason; gives its id, or None when a unique rule finds one like it.

    A run queued behind another (overlap) has its plan task added waiting for its predecessor,
    and woken when the earlier run finishes.

    Its "not before" is the database's clock (ADR 0029), plus the task's `delay`. The engine's
    own work: no audit record (ADR 0030).

    Raises `StateMoveError` for a plan, read or seal task of a run that has ended: work added
    after a cancel or a finish would run with no run to end. A deliver task doesn't hold its run
    open, so it is added whatever the run's state.
    """
    run_id = run_held_open(task.kind, task.run_id)
    if run_id is not None:
        _refuse_unless_open(tx, run_id)
    values = {
        "kind": task.kind,
        "state": "queued" if task.waiting_reason is None else "waiting",
        "waiting_reason": task.waiting_reason,
        "flow_id": task.flow_id,
        "package_version": task.package_version,
        "run_id": task.run_id,
        "partition_id": task.partition_id,
        "delivery_id": task.delivery_id,
        "interval_at": task.interval_at,
        "priority": task.priority,
        "is_hosted": task.is_hosted,
        "trigger": task.trigger,
    }
    key = tx.insert_engine_work(TASK, values)
    if key is None:
        return None
    task_id = UUID(str(key["id"]))
    if task.delay:
        tx.execute(_DELAY, {"id": task_id, "delay": task.delay})
    return task_id


def _refuse_unless_open(tx: Transaction, run_id: UUID) -> None:
    """Locks the run `run_id`; raises `StateMoveError` unless it is queued or running.

    A run that is not there is left to the task's foreign key to refuse.
    """
    run = tx.fetch_one(_RunState, _LOCKED_RUN, {"id": run_id})
    if run is not None and run.state not in ("queued", "running"):
        raise StateMoveError(f"a task cannot be added to a {run.state} run")


def add_seal_task(tx: Transaction, task: NewTask) -> UUID:
    """Adds the seal task `task` unless its partition has one of its kind queued or waiting; gives the id of the open one.

    A slice has one open seal task of each kind, a poll run's, a comparison run's (its trigger
    `comparison`) and an event seal (`is_hosted`), so none takes another's work, and a comparison's
    seal, queued for as long as it reads, never holds up a poll's (newest-version-wins, design
    decision 5; ADR 0061 point 3).
    """
    added = add_task(tx, task)
    if added is not None:
        return added
    params = {
        "partition_id": task.partition_id,
        "is_hosted": task.is_hosted,
        "is_comparison": task.trigger == "comparison",
    }
    open_task = tx.fetch_one(_TaskId, _OPEN_SEAL_TASK, params)
    if open_task is None:  # pragma: no cover - the open one ended between the insert and this read
        raise StoreError("the partition's open seal task ended while another was asked for; ask again")
    return open_task.id
