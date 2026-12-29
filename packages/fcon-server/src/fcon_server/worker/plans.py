"""A plan task's effect, run by a worker's supervisor (engine-tasks, decision 3): what its run reads and seals.

Right after the claim the run is started (queued to running), in a transaction of its own. Then,
in one transaction: the flow's dataset at the task's package version, its slices, a read task and
a seal task of each, and the plan ended done. A dataset has one slice ("All", values `{}`); one
read from a table of slices has a slice per row, and a run of one row's slice plans only that one
(#94, design decision 3). A dataset split by its key's hash is read once through its whole slice
(values `{}`), the read sorting each record into its bucket (several-triggers, decision 3); one
split by a day, a month or a value fails the plan with a lasting error, not built yet, as before. A
`Full()` dataset's read is complete and a `Cursor()` one's changes-only, as the read task decides;
a `Full()` one split by its key's hash fails the plan with a lasting error, not built yet. A
comparison run (`is_comparison`, started by its dataset's comparison schedule, decision 2) reads
complete through the whole slice with the trigger `comparison`; one whose source can't list every
record or fetch one fails the plan in the words of `fcon check`. An event-fed dataset plans no read
(its seals come with events, #37), unless its source lists every record (`list_all`) and its flow
has a schedule: then one read and seal through its whole slice, over every bucket of its key's
hash, its scheduled comparison (webhooks decision 8), whose events are sealed beside it by their own
event seals (newest-version-wins, decision 5). A comparison whose source can't fetch a record by its
key, of a package published before `fcon check` refused it or given a schedule by an operator,
fails the plan with a lasting error in the check's words (`comparison-without-fetch`, decision 6);
its events go on. When the slice's open seal task is another run's (a second flow
on the dataset), the plan is rolled back and tried again later, spending no try: this run's read
would otherwise be left with no seal of its own. The plan's end is fenced by its token: a lost
lease writes nothing.
"""

from dataclasses import dataclass, replace
from typing import Any, cast
from uuid import UUID

from fcon_sdk.core.fetch_rules import COMPARISON_CALLS, comparison_without_fetch, comparison_without_list_or_fetch
from fcon_server.data.partitions import ensure_partition
from fcon_server.engine.attempts import LastingError, PassingError, fail, finish, finish_cancelled, retry
from fcon_server.engine.claims import ClaimedTask
from fcon_server.engine.errors import LeaseLostError, StateMoveError
from fcon_server.engine.runs import start_run
from fcon_server.engine.tasks import NewTask, add_seal_task, add_task
from fcon_server.engine.triggers import Trigger
from fcon_server.store.context import Context
from fcon_server.store.errors import StoreError
from fcon_server.store.transaction import Store, Transaction
from fcon_server.worker.definitions import FlowDataset, change_kind, dataset_of, flow_dataset_of
from fcon_server.worker.reads import RunningTask
from fcon_server.worker.supervised import limit_time, log_ended, retry_after

SLICED = (
    "planning a dataset split by a day, a month or a value is not built yet; read it from a table, or split it by its"
    " key's hash"
)
FULL_SPLIT = (
    "a full read of a dataset split by partition= is not built yet; read it from a table, or find its changes with a"
    " cursor"
)
ANOTHER_RUNS_SEAL = "another run's seal of the slice is still open"


class _SealOfAnotherRun(Exception):
    """The slice's open seal task is another run's: this run's plan waits for it, its transaction rolled back."""


@dataclass(frozen=True)
class _RunSlice:
    """A run's slice, by its values (None for a run of every slice), and whether it is a comparison."""

    slice: dict[str, str] | None
    is_comparison: bool


_SLICE = "SELECT slice, is_comparison FROM fcon.run WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


@dataclass(frozen=True)
class _RunOf:
    """A task's run."""

    run_id: UUID | None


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
    run = _run_slice(tx, claimed)
    pushed = change_kind(found.definition) == "events"
    if pushed and not _compares_in_full(tx, claimed, found.definition):
        finish(tx, claimed)  # split by its key's hash, but its seals come with events (#37)
        return "done"
    refused = _refused_comparison(found, run, pushed=pushed)
    if refused is not None:
        fail(tx, claimed, LastingError(refused))
        return "failed"
    not_built = _not_built(run, found.definition)
    if not_built is not None:
        fail(tx, claimed, LastingError(not_built))
        return "failed"
    slices = _slices(run, found.definition)
    partition_ids = [ensure_partition(tx, dataset.id, dataset.scheme, values).id for values in slices]
    trigger: Trigger = "comparison" if pushed or run.is_comparison else "poll"
    for partition_id in partition_ids:
        _read_and_seal(tx, claimed, partition_id, trigger)
    finish(tx, claimed)
    return "done"


def _run_slice(tx: Transaction, claimed: ClaimedTask) -> _RunSlice:
    """The plan task's run's slice and whether it is a comparison."""
    run = tx.fetch_one(_RunSlice, _SLICE, {"id": _run_of(claimed)})
    assert run is not None  # noqa: S101 - the run the plan task was added to, started in this attempt
    return run


def _refused_comparison(found: FlowDataset, run: _RunSlice, *, pushed: bool) -> str | None:
    """Why the run's comparison can't run, in the words of `fcon check`; None when it is no comparison, or can.

    A pushed dataset's comparison needs a source that fetches (webhooks decision 6); a polled
    dataset's comparison run one that lists every record and fetches (several-triggers, decision 2).
    """
    implements = _implements(found.definition)
    if pushed and "fetch" not in implements:
        refused = comparison_without_fetch(found.flow, found.dataset)
        return f"{refused.message}. {refused.fix}"
    missing = [call for call in COMPARISON_CALLS if call not in implements]
    if run.is_comparison and missing:
        refused = comparison_without_list_or_fetch(found.dataset, missing)
        return f"{refused.message}. {refused.fix}"
    return None


def _implements(definition: dict[str, object]) -> list[str]:
    """The calls the dataset's source implements, as the catalog wrote them."""
    source = cast(dict[str, Any] | None, definition.get("source")) or {}  # Any: as the catalog wrote it
    return list(source.get("implements", []))


def _compares_in_full(tx: Transaction, claimed: ClaimedTask, definition: dict[str, object]) -> bool:
    """Whether a pushed dataset's run reads it whole: its source lists every record, and its flow has a schedule."""
    if "list_all" not in _implements(definition):
        return False
    params = {"flow_id": claimed.flow_id, "version": claimed.package_version}
    found = tx.fetch_one(_Schedule, _FLOW_SCHEDULE, params)
    return found is not None and found.has_schedule


def _not_built(run: _RunSlice, definition: dict[str, object]) -> str | None:
    """Why the run's plan is not built, None when it is.

    A dataset split by `partition=` by a day, a month or a value (a record could move between its
    slices, left for a later change: the owner, 29-Dec-2026), and a `Full()` read split by its key's
    hash, unless the run is a comparison.
    """
    if definition.get("slices") is not None:
        return None
    fields = cast(list[dict[str, Any]], definition["partition"])  # Any: as the catalog wrote it
    if any(field["kind"] != "bucket" for field in fields):
        return SLICED
    if fields and change_kind(definition) == "full" and not run.is_comparison:
        return FULL_SPLIT
    return None


def _slices(run: _RunSlice, definition: dict[str, object]) -> list[dict[str, Any]]:
    """The values of each slice the run reads.

    "All", or the whole slice of a dataset split by its key's hash, both `{}`; the run's one row,
    or every row of the table.
    """
    table = cast(dict[str, Any] | None, definition.get("slices"))  # Any: as the catalog wrote it
    if table is None:
        return [{}]
    if run.slice is not None:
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
