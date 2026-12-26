"""A plan task's effect, run by a worker's supervisor (engine-tasks, decision 3): what its run reads and seals.

Right after the claim the run is started (queued to running), in a transaction of its own. Then,
in one transaction: the flow's dataset at the task's package version, its slices, a read task and
a seal task of each, and the plan ended done. A dataset has one slice ("All", values `{}`); one
read from a table of slices has a slice per row, and a run of one row's slice plans only that one
(#94, design decision 3). A `Full()`
dataset's read is complete and a `Cursor()` one's changes-only, as the read task decides; an
event-fed dataset plans no read (its seals come with events, #37), unless its source lists every
record (`list_all`) and its flow has a schedule: then a read and a seal of each bucket of its key's
hash, its scheduled comparison (webhooks decision 8). A bucket whose events wait for their seal is
planned on a later try of the plan, which comes back spending no try until every bucket is
planned: events that keep coming never hold the free buckets back, and no bucket is skipped. A dataset split by a day, a
month or a value fails the plan with a lasting error, and so its run (the owner's answer A to
question 1 on #82). When the slice's open seal task is another run's (a second flow
on the dataset), the plan is rolled back and tried again later, spending no try: this run's read
would otherwise be left with no seal of its own. The plan's end is fenced by its token: a lost
lease writes nothing.
"""

from dataclasses import dataclass, replace
from itertools import product
from typing import Any, cast
from uuid import UUID

from fcon_server.data.partitions import ensure_partition
from fcon_server.engine.attempts import LastingError, PassingError, fail, finish, finish_cancelled, retry
from fcon_server.engine.claims import ClaimedTask
from fcon_server.engine.errors import LeaseLostError, StateMoveError
from fcon_server.engine.runs import start_run
from fcon_server.engine.settings import Settings
from fcon_server.engine.tasks import NewTask, add_seal_task, add_task
from fcon_server.engine.triggers import Trigger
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


_OPEN_SEAL_RUN = """
    SELECT run_id FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND kind = 'seal' AND partition_id = %(partition_id)s
        AND state IN ('queued', 'waiting')
"""
# The run's read of the slice, once its plan added it.
_PLANNED = """
    SELECT run_id FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND run_id = %(run_id)s AND kind = 'read' AND partition_id = %(partition_id)s
"""
_TASK_RUN = "SELECT run_id FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


@dataclass(frozen=True)
class _Schedule:
    """Whether a flow has a schedule in force: the operator's, else its code's."""

    has_schedule: bool


# The flow's schedule in force at the task's version: the operator's, else the code's, else none.
_FLOW_SCHEDULE = """
    SELECT coalesce(chosen.value, definition.definition -> 'settings' ->> 'schedule', 'none') <> 'none' AS has_schedule
    FROM fcon.catalog_entry AS flow
    JOIN fcon.package_version AS version
        ON version.tenant_id = flow.tenant_id AND version.package = flow.package AND version.version = %(version)s
    JOIN fcon.catalog_definition AS definition
        ON definition.tenant_id = version.tenant_id AND definition.package_version_id = version.id
            AND definition.entry_id = flow.id
    LEFT JOIN fcon.operator_setting AS chosen
        ON chosen.tenant_id = %(tenant_id)s AND chosen.entry_id = flow.id AND chosen.setting = 'schedule'
            AND chosen.value IS NOT NULL
    WHERE flow.tenant_id = %(tenant_id)s AND version.tenant_id = %(tenant_id)s
        AND definition.tenant_id = %(tenant_id)s AND flow.id = %(flow_id)s
"""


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
            ended = _plan(tx, claimed, task.settings)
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


def _plan(tx: Transaction, claimed: ClaimedTask, settings: Settings) -> str:
    """The plan's effect and its end, in the caller's transaction; gives the state the plan ended in."""
    found = flow_dataset_of(tx, claimed)
    dataset = dataset_of(found.dataset_id, found.definition, found.package_version_id)
    if change_kind(found.definition) == "events" and not _compares_in_full(tx, claimed, found.definition):
        finish(tx, claimed)  # split by its key's hash, but its seals come with events (#37)
        return "done"
    slices = _slices(tx, claimed, found.definition)
    if slices is None:
        fail(tx, claimed, LastingError(SLICED))
        return "failed"
    partition_ids = [ensure_partition(tx, dataset.id, dataset.scheme, values).id for values in slices]
    if change_kind(found.definition) == "events":
        return _compare(tx, claimed, settings, partition_ids)
    for partition_id in partition_ids:
        _read_and_seal(tx, claimed, partition_id, "poll")
    finish(tx, claimed)
    return "done"


def _compare(tx: Transaction, claimed: ClaimedTask, settings: Settings, partition_ids: list[UUID]) -> str:
    """A pushed dataset's comparison: a read and seal of each bucket not yet planned that no event seal holds.

    While a bucket's events wait for their seal, the plan comes back for it later, spending no try,
    so events that keep coming never hold the free buckets back, and no bucket is left uncompared.
    """
    to_plan = [each for each in partition_ids if tx.fetch_one(_RunOf, _PLANNED, _planned(claimed, each)) is None]
    waiting = [each for each in to_plan if _sealing_events(tx, claimed, each)]
    for partition_id in to_plan:
        if partition_id not in waiting:
            _read_and_seal(tx, claimed, partition_id, "comparison")
    if waiting:
        return retry(tx, claimed, settings, PassingError(ANOTHER_RUNS_SEAL, spends_try=False))
    finish(tx, claimed)
    return "done"


def _planned(claimed: ClaimedTask, partition_id: UUID) -> dict[str, object]:
    """The parameters of `_PLANNED`: the plan's run and the slice."""
    return {"run_id": _run_of(claimed), "partition_id": partition_id}


def _sealing_events(tx: Transaction, claimed: ClaimedTask, partition_id: UUID) -> bool:
    """Whether the slice's open seal task is another run's: its events wait for it, so this comparison leaves it."""
    found = tx.fetch_one(_RunOf, _OPEN_SEAL_RUN, {"partition_id": partition_id})
    return found is not None and found.run_id != _run_of(claimed)


def _compares_in_full(tx: Transaction, claimed: ClaimedTask, definition: dict[str, object]) -> bool:
    """Whether a pushed dataset's run reads it whole: its source lists every record, and its flow has a schedule."""
    source = cast(dict[str, Any] | None, definition.get("source")) or {}  # Any: as the catalog wrote it
    if "list_all" not in source.get("implements", []):
        return False
    params = {"flow_id": claimed.flow_id, "version": claimed.package_version}
    found = tx.fetch_one(_Schedule, _FLOW_SCHEDULE, params)
    return found is not None and found.has_schedule


def _buckets(fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every slice of a pushed dataset, by its values: each bucket of its key's hash (the SDK splits it no other way)."""
    names = [str(field["name"]) for field in fields]
    return [dict(zip(names, values, strict=True)) for values in product(*(range(f["buckets"]) for f in fields))]


def _slices(tx: Transaction, claimed: ClaimedTask, definition: dict[str, object]) -> list[dict[str, Any]] | None:
    """The values of each slice the run reads; None when not built.

    "All"; each bucket of a pushed dataset; the run's one row, or every row of the table.
    """
    table = cast(dict[str, Any] | None, definition.get("slices"))  # Any: as the catalog wrote it
    if table is None and change_kind(definition) == "events":
        return _buckets(cast(list[dict[str, Any]], definition["partition"]))
    if table is None:
        return None if definition["partition"] else [{}]
    run = tx.fetch_one(_RunSlice, _SLICE, {"id": _run_of(claimed)})
    if run is not None and run.slice is not None:
        return [run.slice]
    field = str(table["field"])
    return [{field: str(row["name"])} for row in cast(list[dict[str, Any]], table["rows"])]


def _read_and_seal(tx: Transaction, claimed: ClaimedTask, partition_id: UUID, trigger: Trigger) -> None:
    """Adds the run's read and seal tasks of the slice, started by `trigger` (ADR 0056); raises `_SealOfAnotherRun` when its open seal is another run's."""
    run_id = _run_of(claimed)
    read = NewTask("read", claimed.flow_id, claimed.package_version, run_id, partition_id, trigger=trigger)
    add_task(tx, read)
    seal_id = add_seal_task(tx, replace(read, kind="seal"))
    seal = tx.fetch_one(_RunOf, _TASK_RUN, {"id": seal_id})
    if seal is None or seal.run_id != run_id:
        raise _SealOfAnotherRun
