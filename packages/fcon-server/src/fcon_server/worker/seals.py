"""A seal task's effect, run by a worker's supervisor (engine-tasks, decision 4): its run's done reads sealed.

In one transaction, held to the seal's time limit: the run locked first (engine-core, decision
5), each done read of the run (`reads_to_seal`, a read kept under its task's id) sealed in id
order (`sealing.seal_in`, which makes the deliveries), and the task ended done, fenced by its
token, so a lost lease rolls the seal back. A read that cannot be sealed (`EmptySliceError`: a
complete read found nothing in a slice that may not be empty) has the run's done reads cleaned up
and fails the task, so the run fails and the slice is free for the next run; so does a route
whose definition names no flow in the catalog, whose deliveries could get no task. A pushed
dataset's comparison seal hands the events that came meanwhile, which found it holding their slice,
to a hosted seal of their own (webhooks review 2). A database error,
or a seal over its time limit, tries it again later; the reads stay open.
"""

from dataclasses import dataclass
from uuid import UUID

from fcon_server.data.reading import clean_up_in
from fcon_server.data.sealing import seal_in
from fcon_server.data.versions import EmptySliceError
from fcon_server.delivery.deliver_tasks import RouteWithoutFlowError
from fcon_server.engine.attempts import LastingError, fail, finish
from fcon_server.engine.barrier import reads_to_seal
from fcon_server.engine.claims import ClaimedTask
from fcon_server.engine.errors import LeaseLostError
from fcon_server.engine.runs import lock_run
from fcon_server.events.inbox import ensure_seal_tasks, pushed_dataset
from fcon_server.store.context import Context
from fcon_server.store.errors import StoreError
from fcon_server.store.transaction import Store, Transaction
from fcon_server.worker.definitions import change_kind, dataset_of, partition_of
from fcon_server.worker.reads import RunningTask
from fcon_server.worker.supervised import limit_time, log_ended, retry_after


def run_seal(store: Store, context: Context, task: RunningTask, time_limit_s: float) -> None:
    """Runs the claimed seal task in the task's tenant, its transaction held to `time_limit_s`, and ends it.

    Raises `LeaseLostError` when the claim's token is no longer the task's: nothing of the seal is written.
    """
    claimed = task.claimed
    try:
        with store.transaction(context) as tx:
            limit_time(tx, time_limit_s)
            _seal(tx, claimed)
        ended = "done"
    except LeaseLostError:
        raise
    except EmptySliceError as err:
        name = _dataset_name(store, context, claimed)
        with store.transaction(context) as tx:
            _clean_up(tx, claimed, f"the read of {name} {err.reason}")
        ended = "failed"
    except RouteWithoutFlowError as err:
        with store.transaction(context) as tx:
            _clean_up(tx, claimed, str(err))
        ended = "failed"
    except StoreError as err:
        ended = retry_after(store, context, task, err)
    log_ended(claimed, ended)


def _run_of(claimed: ClaimedTask) -> UUID:
    """The seal task's run: every seal task has one."""
    assert claimed.run_id is not None  # noqa: S101 - a seal task is added to its run (engine-core, decision 4)
    return claimed.run_id


def _seal(tx: Transaction, claimed: ClaimedTask) -> None:
    """Seals the run's done reads in id order and ends the task done, in the caller's transaction."""
    lock_run(tx, _run_of(claimed))
    partition = partition_of(tx, claimed)
    dataset = dataset_of(partition.dataset_id, partition.definition, partition.package_version_id)
    for read_id in reads_to_seal(tx, claimed).done:
        seal_in(tx, dataset, read_id)
    finish(tx, claimed)
    if change_kind(partition.definition) == "events" and tx.fetch_one(
        _Waiting, _EVENT_WAITING, {"id": claimed.partition_id}
    ):
        # events stored while this comparison's seal held the slice got it instead of a hosted seal of their own
        ensure_seal_tasks(tx, pushed_dataset(tx, partition.dataset_name), [_partition_of(claimed)])


@dataclass(frozen=True)
class _Waiting:
    """An event of the slice still waiting for its seal."""

    id: UUID


_EVENT_WAITING = """
    SELECT id FROM fcon.inbox_event WHERE tenant_id = %(tenant_id)s AND partition_id = %(id)s AND state = 'waiting'
    LIMIT 1
"""


def _partition_of(claimed: ClaimedTask) -> UUID:
    """The seal task's slice: every seal task has one."""
    assert claimed.partition_id is not None  # noqa: S101 - a seal task names its partition (engine-tasks, decision 4)
    return claimed.partition_id


def _dataset_name(store: Store, context: Context, claimed: ClaimedTask) -> str:
    """The full name of the seal task's dataset."""
    with store.transaction(context) as tx:
        return partition_of(tx, claimed).dataset_name


def _clean_up(tx: Transaction, claimed: ClaimedTask, reason: str) -> None:
    """Cleans up the run's done reads and fails the task with `reason`, in the caller's transaction."""
    lock_run(tx, _run_of(claimed))
    for read_id in reads_to_seal(tx, claimed).done:
        clean_up_in(tx, read_id)
    fail(tx, claimed, LastingError(reason))
