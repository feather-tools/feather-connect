"""A plan task's effect, run by a worker's supervisor (engine-tasks, decision 3): what its run reads and seals.

Right after the claim the run is started (queued to running), in a transaction of its own. Then,
in one transaction: the flow's dataset at the task's package version, its slices, a read task and
a seal task of each, and the plan ended done. A dataset has one slice ("All", values `{}`); one
read from a table of slices has a slice per row, and a run of one row's slice plans only that one
(#94, design decision 3). A `Full()`
dataset's read is complete and a `Cursor()` one's changes-only, as the read task decides; an
event-fed dataset plans no read (its seals come with events, #37). A dataset split by a day, a
month or a value fails the plan with a lasting error, and so its run (the owner's answer A to
question 1 on #82). When the slice's open seal task is another run's (a second flow
on the dataset), the plan is rolled back and tried again later, spending no try: this run's read
would otherwise be left with no seal of its own. The plan's end is fenced by its token: a lost
lease writes nothing.
"""

from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID

from fcon_server.data.partitions import ensure_partition
from fcon_server.engine.attempts import LastingError, PassingError, fail, finish, finish_cancelled, retry
from fcon_server.engine.claims import ClaimedTask
from fcon_server.engine.errors import LeaseLostError, StateMoveError
from fcon_server.engine.runs import start_run
from fcon_server.engine.tasks import NewTask, add_seal_task, add_task
from fcon_server.store.context import Context
from fcon_server.store.errors import StoreError
from fcon_server.store.transaction import Store, Transaction
from fcon_server.worker.definitions import change_kind, dataset_of, flow_dataset_of
from fcon_server.worker.reads import RunningTask
from fcon_server.worker.supervised import limit_time, log_ended, retry_after

SLICED = "planning a dataset split by a day, a month or a value is not built yet; read it from a table"
ANOTHER_RUNS_SEAL = "another run's seal of the slice is still open"


class _SealOfAnotherRun(Exception):
    """The slice's open seal task is another run's: this run's plan waits for it, its transaction rolled back."""


@dataclass(frozen=True)
class _RunSlice:
    """A run's slice, by its values; None for a run of every slice."""

    slice: dict[str, str] | None


_SLICE = "SELECT slice FROM fcon.run WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


@dataclass(frozen=True)
class _RunOf:
    """A task's run."""

    run_id: UUID | None


_TASK_RUN = "SELECT run_id FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


def run_plan(store: Store, context: Context, task: RunningTask, time_limit_s: float) -> None:
    """Runs the claimed plan task in the task's tenant, each transaction held to `time_limit_s`, and ends it.

    A run cancelled meanwhile ends the plan cancelled; a database error, or a statement over the
    time limit, tries it again later. Raises `LeaseLostError` when the claim's token is no longer
    the task's: nothing of the plan is written.
    """
    claimed = task.claimed
    try:
        with store.transaction(context) as tx:
            limit_time(tx, time_limit_s)
            start_run(tx, _run_of(claimed))
        with store.transaction(context) as tx:
            limit_time(tx, time_limit_s)
            ended = _plan(tx, claimed)
    except LeaseLostError:
        raise
    except _SealOfAnotherRun:  # a seal that took this run's read would end the other run's
        with store.transaction(context) as tx:
            ended = retry(tx, claimed, task.settings, PassingError(ANOTHER_RUNS_SEAL, spends_try=False))
    except StateMoveError:  # its run ended (cancelled) since the claim: it takes no tasks
        with store.transaction(context) as tx:
            finish_cancelled(tx, claimed)
        ended = "cancelled"
    except StoreError as err:
        ended = retry_after(store, context, task, err)
    log_ended(claimed, ended)


def _run_of(claimed: ClaimedTask) -> UUID:
    """The plan task's run: every plan task has one."""
    assert claimed.run_id is not None  # noqa: S101 - a plan task is added to its run (engine-core, decision 4)
    return claimed.run_id


def _plan(tx: Transaction, claimed: ClaimedTask) -> str:
    """The plan's effect and its end, in the caller's transaction; gives the state the plan ended in."""
    found = flow_dataset_of(tx, claimed)
    dataset = dataset_of(found.dataset_id, found.definition, found.package_version_id)
    if change_kind(found.definition) == "events":  # split by its key's hash, but its seals come with events (#37)
        finish(tx, claimed)
        return "done"
    slices = _slices(tx, claimed, found.definition)
    if slices is None:
        fail(tx, claimed, LastingError(SLICED))
        return "failed"
    for values in slices:
        _read_and_seal(tx, claimed, ensure_partition(tx, dataset.id, dataset.scheme, values).id)
    finish(tx, claimed)
    return "done"


def _slices(tx: Transaction, claimed: ClaimedTask, definition: dict[str, object]) -> list[dict[str, str]] | None:
    """The values of each slice the run reads: "All"; the run's one row, or every row of the table; None when not built."""
    table = cast(dict[str, Any] | None, definition.get("slices"))  # Any: as the catalog wrote it
    if table is None:
        return None if definition["partition"] else [{}]
    run = tx.fetch_one(_RunSlice, _SLICE, {"id": _run_of(claimed)})
    if run is not None and run.slice is not None:
        return [run.slice]
    field = str(table["field"])
    return [{field: str(row["name"])} for row in cast(list[dict[str, Any]], table["rows"])]


def _read_and_seal(tx: Transaction, claimed: ClaimedTask, partition_id: UUID) -> None:
    """Adds the run's read and seal tasks of the slice; raises `_SealOfAnotherRun` when its open seal is another run's."""
    run_id = _run_of(claimed)
    add_task(tx, NewTask("read", claimed.flow_id, claimed.package_version, run_id, partition_id))
    seal_id = add_seal_task(tx, NewTask("seal", claimed.flow_id, claimed.package_version, run_id, partition_id))
    seal = tx.fetch_one(_RunOf, _TASK_RUN, {"id": seal_id})
    if seal is None or seal.run_id != run_id:
        raise _SealOfAnotherRun
