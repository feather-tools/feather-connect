"""A read task's effect, run by a worker (running-work, "Running a read"; design decision 7).

The task names its partition: a slice of a dataset, the whole dataset being its one partition, or
the whole slice (values `{}`) of a dataset split by `partition=`, whose read sorts each record into
its slice (several-triggers, decision 3). From it come the dataset's definition at the task's
package version and the slice's values. A `Full()` read is a complete read of the slice, and so is
a comparison (the task's trigger `comparison`), which lists every record (`list_all`, webhooks
decision 8): through the whole slice, complete over it and every slice the dataset has, every bucket
of a pushed one's key's hash (`complete_slices`); any other a changes-only read from the slice's
position, less the dataset's look-back in force (`look_back.starts_from`). The read opens its
slice's version under the task's id before its source is asked, and holds it to its last seal, in
its way: a comparison takes the way `comparison` where the definition in force fetches by key, any
other read `read` (newest-version-wins, decision 5; `start_task_read`). #53's session (`fcon_server.hosting.session.run_read`) hands the read to the host,
checks each block again and writes it fenced by the task's token, so a worker that lost its
claim writes nothing; its transforms' lookups are pinned per read, under the task's id, which
every attempt shares (route-transforms, decision 4). Here its ending becomes the engine's: done with the read's counts on the
task; else the read cleaned up, then the task tried again, failed, cancelled, its crash counted,
or, when its lease was lost or the worker stopped it, left for the sweeper. A read of a
connection that signs in with OAuth2 gets its side's token before its host starts: a failed
sign-in fails the task, lasting; one to wait for puts it off, spending no try (oauth2-tokens,
design decisions 5 and 6). A token the system turned down is marked stale and the read run again
at once, spending no try, once; turned down again after a newer token, the read fails and the side
pauses (design decision 8; `end_rejected`). A read whose dataset names a budget asks for its calls
through the session (`calls_of`): one that reaches a limit is parked waiting for the budget,
spending no try, its version, cursor and read lock kept, and its next claim carries on from the
cursor; one that never fits fails, lasting (call-budgets, design decisions 6 to 8).
"""

import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import partial
from typing import cast
from uuid import UUID

from fcon_sdk.core.partitions import Values
from fcon_sdk.values import JsonValue, Partition
from fcon_server import budgets
from fcon_server.connections.for_tasks import TaskValues
from fcon_server.connections.named import of_slice
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.connections.tokens import (
    PAUSED,
    HandedToken,
    Rejection,
    SignInFailed,
    SignInKit,
    WaitForSignIn,
    turned_down,
)
from fcon_server.data import lookups
from fcon_server.data.lookups import PinnedLookups
from fcon_server.data.reading import Read, clean_up_in, park_read, resume_parked, start_read
from fcon_server.data.versions import Dataset, OtherWayInProgressError, ReadInProgressError, Way
from fcon_server.engine.attempts import (
    LastingError,
    PassingError,
    end_crashed,
    fail,
    finish_cancelled,
    finish_read,
    put_off,
    rerun_after_rejection,
    retry,
    retry_database_error,
    sign_in_rerun_used,
)
from fcon_server.engine.claims import ClaimedTask
from fcon_server.engine.errors import LeaseLostError
from fcon_server.engine.leases import renew
from fcon_server.engine.settings import Settings
from fcon_server.events.inbox import NotPushedError, PushedDataset, ask_again, ensure_seal_tasks, pushed_dataset
from fcon_server.hosting import session
from fcon_server.hosting.calls import Calls, TaskBudgets
from fcon_server.hosting.session import DatasetChecks, ReadEnding, ReadRequest
from fcon_server.store.context import Context
from fcon_server.store.errors import StoreError
from fcon_server.store.transaction import Store, Transaction
from fcon_server.worker.checks import Checked, Checks, can_fetch, check_missing, count_missing
from fcon_server.worker.definitions import (
    PartitionDefinition,
    change_kind,
    comparison_slices,
    dataset_of,
    partition_of,
)
from fcon_server.worker.handing import connection_values
from fcon_server.worker.hosts import Host, HostedCode
from fcon_server.worker.log_lines import TaskLogLines
from fcon_server.worker.look_back import starts_from
from fcon_server.worker.seal_orphans import clean_up_seal_orphans

log = logging.getLogger("fcon.worker")

OVER_TIME = "over its time limit"
READ_OVER_TIME = (
    "over its time limit, and what it read is not kept, so each try starts over: raise FCON_WORKER_READ_TIME_LIMIT "
    "on the workers, or read less at a time (smaller slices); a read that hangs needs its source or its package fixed"
)
READ_GOES_ON = "over its time limit, part of what it read stored: its next try goes on from there"
CRASHED = "its package crashed"
INCOMPLETE = "its package said a complete read was done before its last block"
WAITING_FOR_SIGN_IN = "waiting for the connection's sign-in"
TOKEN_REJECTED = "token_rejected"  # noqa: S105  # an outcome: how a host says the system turned its token down (decision 7)


@dataclass(frozen=True)
class _Package:
    """The package a task's flow is in."""

    package: str


_FLOW_PACKAGE = "SELECT package FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(flow_id)s"


def package_of(store: Store, context: Context, claimed: ClaimedTask) -> str:
    """The package of the claimed task's flow, whose code at the task's version runs it."""
    with store.transaction(context) as tx:
        found = tx.fetch_one(_Package, _FLOW_PACKAGE, {"flow_id": claimed.flow_id})
    assert found is not None  # noqa: S101 - a task's flow is in its tenant's catalog (a foreign key)
    return found.package


def calls_of(store: Store, context: Context, claimed: ClaimedTask) -> Calls | None:
    """The claimed task's calls, for a task whose dataset or route names a budget; None for one that names none.

    The budget and its priority come from the catalog (`budgets.task_budget`), never from the host.
    """
    with store.transaction(context) as tx:
        found = budgets.task_budget(tx, claimed.id)
        waits = budgets.budget_waits(tx, claimed.id)
    if found is None:
        return None
    service = TaskBudgets(store, claimed.tenant_id, found)
    return Calls(
        service,
        waits_without_progress=waits.budget_waits_without_progress,
        waited_until=waits.budget_waited_until,
        cursors_seen=frozenset(waits.budget_cursors_seen),
    )


def _dataset(partition: PartitionDefinition) -> Dataset:
    """What the read needs to know of the dataset, from its definition."""
    return dataset_of(partition.dataset_id, partition.definition, partition.package_version_id)


def _lists_all(claimed: ClaimedTask) -> bool:
    """Whether the read is a comparison, which lists every record: its trigger says so, whatever the dataset's change."""
    return claimed.trigger == "comparison"


def _is_complete(partition: PartitionDefinition, claimed: ClaimedTask) -> bool:
    """Whether the read is complete: the dataset's change is found by reading it whole (`Full()`), or it lists all."""
    return change_kind(partition.definition) == "full" or _lists_all(claimed)


def complete_slices(tx: Transaction, partition: PartitionDefinition, claimed: ClaimedTask) -> list[Values]:
    """The slices a complete read covers: its own; for a comparison through the whole slice, every slice too.

    A comparison's task names the whole slice (values `{}`): it is complete over that, every slice
    the dataset has, and every bucket of a split by its key's hash (`comparison_slices`, ADR 0061
    point 1). One planned before (a bucket's own) covers its own slice only.
    """
    values = cast(Values, partition.values)
    if not _lists_all(claimed) or values:
        return [values]
    return comparison_slices(tx, partition.dataset_id, partition.definition)


READ_TIME_LIMIT_S = 3600.0  # an operator's setting, FCON_WORKER_READ_TIME_LIMIT (design decision 3)
STUCK_AFTER_LIMITS = 2  # a read open this many time limits is stuck: its worker would have stopped it (#264)


@dataclass(frozen=True)
class _OpenSince:
    """When the read holding a slice began, and whether it has held it too long to be running still."""

    read_started_at: datetime
    is_stuck: bool


# A read whose task waits or is queued (parked for a budget, or taken back to resume), or whose task moved
# within the same time (claimed again after a budget wait, its lease renewed), is not stuck, however old.
_OPEN_SINCE = """
    SELECT v.read_started_at,
        v.read_started_at < statement_timestamp() - make_interval(secs => %(stuck_s)s) AND NOT EXISTS (
            SELECT FROM fcon.task AS t
            WHERE t.tenant_id = %(tenant_id)s AND t.id = v.read_id AND (t.state IN ('queued', 'waiting')
                OR t.updated_at > statement_timestamp() - make_interval(secs => %(stuck_s)s))
        ) AS is_stuck
    FROM fcon.version AS v WHERE v.tenant_id = %(tenant_id)s AND v.id = %(id)s
"""
STUCK_READ = (
    'the slice "%s" has been held since %s by open version %s, longer than a read may run: look at the task'
    " reading it, and cancel it if it is stuck"
)


@dataclass(frozen=True)
class RunningTask:
    """A claimed task as its thread runs it: its claim, the engine's settings, whether its renewal gave it up.

    `key` is the worker's FCON_ENCRYPTION_KEY, which opens its connection's secrets; None when the
    worker has none. `allow_http` is FCON_SIGN_IN_ALLOW_HTTP, for simulated systems only.
    `send_within`, when its renewal gives it, is the seconds left before the task is given up (#255).
    `read_time_limit_s` is the worker's FCON_WORKER_READ_TIME_LIMIT: a read open much longer is stuck (#264).
    """

    claimed: ClaimedTask
    settings: Settings
    given_up: threading.Event = field(default_factory=threading.Event)
    key: EncryptionKey | None = field(default=None, repr=False)
    allow_http: bool = False
    send_within: Callable[[], float] | None = field(default=None, repr=False, compare=False)
    read_time_limit_s: float = READ_TIME_LIMIT_S

    @property
    def sign_in_kit(self) -> SignInKit:
        """What the task's connection signs in with: the worker's key and the development setting."""
        return SignInKit(self.key, allow_http=self.allow_http)


def partition_of_task(store: Store, context: Context, claimed: ClaimedTask) -> PartitionDefinition:
    """The claimed task's partition, with its dataset's entry and definition at the task's version."""
    with store.transaction(context) as tx:
        return partition_of(tx, claimed)


def _request(
    code: HostedCode, partition: PartitionDefinition, start: JsonValue, values: TaskValues, claimed: ClaimedTask
) -> ReadRequest:
    """What the host is handed: the package, the dataset by its name in the package, the slice, where the read starts.

    And `values`, its source's connection's settings and secrets (`handing.connection_values`).
    The whole slice is handed as no slice: the host would keep only the records of a slice it is
    given, and the whole slice's values say none.
    """
    return ReadRequest(
        package=code.hosted.package,
        contract=code.contract,
        modules=(code.module,),
        dataset=partition.dataset_name.removeprefix(f"{partition.package}."),
        position=start,
        settings=values.settings,
        secrets=values.secrets,
        partition=Partition(partition.values) if partition.values else None,
        list_all=_lists_all(claimed),
        sign_in=values.sign_in,
    )


def _handed_start(read: Read) -> JsonValue:
    """Where the host's read starts: a read resumed after waiting for its budget carries on from its cursor, once it has one.

    Else the read's start (`_set_start`); a new read has no cursor.
    """
    return read.start if read.cursor is None else cast(JsonValue, read.cursor)  # as the host's block gave it


def end_read(  # noqa: PLR0913  # where it runs, the task, its read and ending, the token its host was handed
    store: Store,
    context: Context,
    task: RunningTask,
    read: Read,
    ending: ReadEnding,
    handed: HandedToken | None,
    *,
    started_at: JsonValue = None,
    resumable: bool = True,
    got_on: bool = False,
) -> None:
    """Ends the task as its read ended: done with its counts; parked for its budget; else its read cleaned up, then as the ending says.

    `handed` is the token its host was handed, None when its connection signs in no way;
    `started_at` the slice's position as the attempt found it, which a seal partway moves. A host
    the supervisor stopped for a lost lease or a stopping worker ends nothing: the sweeper returns
    the task. A read waiting for its budget keeps its read for its next claim, when `resumable`:
    a pushed dataset's comparison lists every record again whatever its cursor, so it is not,
    until its list has ended. A complete read whose list ended keeps its read however the attempt
    ends, and spends no try when its checks `got_on` (`_end_kept`).
    """
    if ending.outcome == "done":
        with store.transaction(context) as tx:
            finish_read(tx, task.claimed, read.counts())
        return
    if ending.waited is not None and not is_given_up(task, ending):
        _park(store, context, task, read, ending.waited, keep=resumable or read.list_asked is not None)
        return
    if read.list_asked is not None and not is_given_up(task, ending):
        _end_kept(store, context, task, read, (ending, handed), got_on=got_on)
        return
    if is_given_up(task, ending) or not fenced_clean_up(store, context, task, read.read_id):
        log.warning("task %s: given up, nothing more written; the sweeper returns it", task.claimed.id)
        return
    with store.transaction(context) as tx:
        end_attempt(tx, task, ending, handed, got_on=_got_on(tx, task.claimed, read, started_at))


@dataclass(frozen=True)
class _TaskState:
    """A task's state."""

    state: str


_TASK_STATE = "SELECT state FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


def _end_kept(  # noqa: PLR0913  # where it runs, the task, its read, how it ended, whether its checks got on
    store: Store,
    context: Context,
    task: RunningTask,
    read: Read,
    ended: tuple[ReadEnding, HandedToken | None],
    *,
    got_on: bool,
) -> None:
    """Ends the attempt of a read whose list ended, its read kept for the next attempt, which goes on from what is stored.

    Spending no try when its checks `got_on`; cleaned up once the task has failed or was
    cancelled, so nothing of it is kept (newest-version-wins, design decision 7). In one
    transaction fenced by the task's claim: a lost claim writes nothing, and raises `LeaseLostError`.
    """
    ending, handed = ended
    if ending.outcome == "passing":
        ending = replace(ending, spends_try=ending.spends_try and not got_on)
    with store.transaction(context) as tx:
        park_read(tx, read.read_id)
        end_attempt(tx, task, ending, handed, got_on=got_on)
        found = tx.fetch_one(_TaskState, _TASK_STATE, {"id": task.claimed.id})
        assert found is not None  # noqa: S101 - the task it just ended
        if found.state in ("failed", "cancelled"):
            clean_up_in(tx, read.read_id)


def _got_on(tx: Transaction, claimed: ClaimedTask, read: Read, started_at: JsonValue) -> bool:
    """Whether the read's own seals moved its slice's position off `started_at`, so its next try starts further on.

    Another read of the slice may have moved it meanwhile: that is no progress of this one.
    """
    has_sealed = any(sealed.partition_id == claimed.partition_id for sealed in read.results)
    return has_sealed and partition_of(tx, claimed).position != started_at


def _park(  # noqa: PLR0913  # where it runs, the task, its read, the wait, and whether the read is kept
    store: Store, context: Context, task: RunningTask, read: Read, waited: budgets.MustWait, *, keep: bool
) -> None:
    """Parks the task waiting for its budget, its read kept for its next claim to carry on from its cursor.

    A read that cannot carry on from a cursor (`keep` False), or that the park ended cancelled, as
    asked, is cleaned up instead. In one transaction fenced by the task's claim: a lost claim
    writes nothing, and the sweeper returns the task, whose next claim cleans the read up.
    """
    try:
        with store.transaction(context) as tx:
            parked = budgets.park(
                tx,
                task.claimed,
                waited.budget,
                waited.until,
                window=waited.window,
                calls=waited.calls,
                priority=waited.priority,
                progressed=waited.progressed,
                cursors=waited.cursors,
            )
            if not keep or parked == "cancelled":
                clean_up_in(tx, read.read_id)
            else:
                park_read(tx, read.read_id)
    except LeaseLostError:
        log.warning("task %s: given up, its lease is lost; nothing more written", task.claimed.id)


def is_given_up(task: RunningTask, ending: ReadEnding) -> bool:
    """Whether the read's end is the sweeper's to settle: its lease lost, or its host stopped for no fault of the task."""
    crash = ending.crash
    return ending.outcome == "lease_lost" or task.given_up.is_set() or (crash is not None and not crash.caused_by_task)


def end_without_sign_in(tx: Transaction, task: RunningTask, outcome: SignInFailed | WaitForSignIn) -> None:
    """Ends the attempt of a task whose connection gave it no token: failed, lasting, or put off spending no try.

    In the caller's transaction, fenced by the task's token (`LeaseLostError` once lost).
    """
    if isinstance(outcome, SignInFailed):
        fail(tx, task.claimed, LastingError(outcome.message))
    else:
        put_off(tx, task.claimed, WAITING_FOR_SIGN_IN, outcome.wait)


def rejection_of(tx: Transaction, task: RunningTask, handed: HandedToken | None) -> Rejection:
    """What follows the system turning down the token the task's host was handed: the task run again, or the side paused.

    In the caller's transaction, fenced by the task's token (`LeaseLostError` once lost); marks the
    token stale, or pauses the side (`tokens.turned_down`).
    """
    assert handed is not None  # noqa: S101 - the session takes token_rejected only from a task handed a token
    return turned_down(tx, handed, rerun_used=sign_in_rerun_used(tx, task.claimed))


def end_rejected(tx: Transaction, task: RunningTask, rejection: Rejection, reason: str) -> None:
    """Ends the attempt of a task whose token the system turned down: run again at once, or failed saying so.

    A rerun spends no try and no wait, and uses the task's allowance (design decision 8); `reason`
    is the host's. In the caller's transaction, fenced by the task's token.
    """
    if rejection == "rerun":
        rerun_after_rejection(tx, task.claimed, reason)
    else:
        fail(tx, task.claimed, LastingError(PAUSED))


def end_attempt(
    tx: Transaction, task: RunningTask, ending: ReadEnding, handed: HandedToken | None, *, got_on: bool = False
) -> None:
    """Ends the attempt of a read that did not end done, as its ending says: tried again, its crash counted, cancelled or failed.

    A token turned down is the task's to run again, or its failure (`end_rejected`); `handed` is
    the token its host was handed. One stopped over its time limit spends its try, though it wrote
    blocks, since they are thrown away and its next try starts over: only a read that `got_on`,
    having sealed part of the way and moved its slice's position, starts further on and spends none
    (issue 179, convention 19). In the caller's transaction, fenced by the task's token
    (`LeaseLostError` once lost).
    """
    crash = ending.crash
    if crash is not None and crash.kind == "time_limit":
        message = OVER_TIME  # an event seal's, which has no setting of its own
        if task.claimed.kind == "read":
            message = READ_GOES_ON if got_on else READ_OVER_TIME
        retry(tx, task.claimed, task.settings, PassingError(message, spends_try=not got_on))
    elif crash is not None:
        end_crashed(tx, task.claimed, task.settings)
    elif ending.outcome == "cancelled":
        finish_cancelled(tx, task.claimed)
    elif ending.outcome == TOKEN_REJECTED:
        end_rejected(tx, task, rejection_of(tx, task, handed), ending.reason or "")
    elif ending.outcome == "passing" and ending.held_by is not None:  # a slice another read holds, met partway
        waiting = _waiting(tx, task, ending.held_by, said=ending.reason)
        retry(tx, task.claimed, task.settings, replace(waiting, spends_try=waiting.spends_try and not got_on))
    elif ending.outcome == "passing":
        error = PassingError(ending.reason or "", ending.retry_after, spends_try=ending.spends_try)
        retry(tx, task.claimed, task.settings, error)
    else:
        fail(tx, task.claimed, LastingError(ending.reason or ""))


@dataclass(frozen=True)
class _Orphan:
    """An open version's read task, and that task's run, which has ended."""

    read_id: UUID
    run_id: UUID


# An open version kept under a read task whose run has ended, or that was cancelled: no seal will ever take it.
_ORPHAN = """
    SELECT version.read_id, task.run_id FROM fcon.version AS version
    JOIN fcon.task AS task ON task.tenant_id = version.tenant_id AND task.id = version.read_id AND task.kind = 'read'
    JOIN fcon.run AS run ON run.tenant_id = task.tenant_id AND run.id = task.run_id
    WHERE version.tenant_id = %(tenant_id)s AND task.tenant_id = %(tenant_id)s AND run.tenant_id = %(tenant_id)s
        AND version.id = %(version_id)s AND version.state = 'open'
        AND task.state <> 'claimed' AND (run.state IN ('succeeded', 'failed', 'cancelled') OR task.state = 'cancelled')
"""


def _clean_up_ended_read(store: Store, context: Context, version_id: UUID) -> bool:
    """Cleans up the read holding `version_id` when it is a read task's whose run ended, or that was cancelled; whether it did.

    Its seal failed on its last try, its run was cancelled between its read and its seal, or the
    task was cancelled while it waited for its budget with its read kept (convention 19), so
    nothing will ever seal it. A read made outside a task (`fcon data read`), and one whose task is
    still claimed, is never touched.
    """
    with store.transaction(context) as tx:
        found = tx.fetch_all(_Orphan, _ORPHAN, {"version_id": version_id})
        for orphan in found:
            clean_up_in(tx, orphan.read_id)
    for orphan in found:
        log.info(
            "read task %s of run %s, which has ended, held a slice open: cleaned up", orphan.read_id, orphan.run_id
        )
    return bool(found)


def _free(store: Store, context: Context, partition_id: UUID, version_id: UUID) -> bool:
    """Cleans up the read holding the slice's version when no task will seal it: an ended run's, an event seal's left open."""
    return _clean_up_ended_read(store, context, version_id) or clean_up_seal_orphans(store, context, partition_id)


def fetches_in_force(store: Store, context: Context, partition: PartitionDefinition) -> bool:
    """Whether the task's pushed dataset can fetch by key in its definition in force, the catalog's latest, whatever the task's version."""
    with store.transaction(context) as tx:
        return pushed_dataset(tx, partition.dataset_name).event_kind == "trigger"


def _way(store: Store, context: Context, partition: PartitionDefinition, claimed: ClaimedTask) -> Way:
    """How the read task takes its slice: a comparison by its own way, where its dataset can fetch; any other a batch read.

    Without `fetch` nothing could settle which of two overlapping copies is newer, so every read
    of the slice takes turns (newest-version-wins, design decision 5). So does a comparison of a
    dataset no longer fed by events in force, a deployment since having taken its `compare=` out,
    as a pushed dataset's whose fetch was taken away.
    """
    if not _lists_all(claimed):
        return "read"
    try:
        return "comparison" if fetches_in_force(store, context, partition) else "read"
    except NotPushedError:
        return "read"


def checks_of_read(partition: PartitionDefinition, way: Way) -> DatasetChecks:
    """What the supervisor checks a read's blocks against: as a fetching dataset's where its source fetches, or where it compares.

    A comparison runs beside the slice's event fetches because the definition in force fetches
    (`_way`), even when the task's pinned version does not; so a package built with an earlier
    fcon-sdk is refused for it too (Codex's round 6, level 1).
    """
    return DatasetChecks(fetches=way == "comparison" or can_fetch(partition))


def start_task_read(  # noqa: PLR0913  # where it runs, what it reads, the task, its slice, and how
    store: Store,
    context: Context,
    dataset: Dataset,
    task: ClaimedTask,
    values: Values,
    *,
    complete: Sequence[Values] | None,
    way: Way,
) -> Read:
    """Starts the task's read of its slice of `values` under its id, holding the slice from now to its last seal.

    A complete read of the slices `complete`, or, when None, a changes-only one whose version of
    the slice of `values` is opened now, before its source is asked (newest-version-wins, design decision 5). A slice held by a read no seal will
    take (an ended run's, a failed or cancelled event seal's, of any way) is cleaned up first. Raises
    `ReadInProgressError` when another read of the way, still to be sealed, holds it.
    """
    partition_id = cast(UUID, task.partition_id)  # a read or seal task names its slice

    def opened() -> Read:
        read = start_read(store, context, dataset, complete, read_id=task.id, way=way)
        read.frees = partial(_free, store, context)
        if complete is None:
            read.open_changes(values)
        return read

    try:
        return opened()
    except ReadInProgressError as err:
        if not _free(store, context, partition_id, err.version_id):
            raise
        return opened()


def _started(
    store: Store, context: Context, dataset: Dataset, partition: PartitionDefinition, task: ClaimedTask
) -> Read:
    """Starts the task's read (`start_task_read`) by its way, and sets where it starts."""
    way = _way(store, context, partition, task)
    values = cast(Values, partition.values)
    complete = None
    if _is_complete(partition, task):
        with store.transaction(context) as tx:
            complete = complete_slices(tx, partition, task)
    read = start_task_read(store, context, dataset, task, values, complete=complete, way=way)
    _set_start(store, context, read, partition, task)
    return read


def _set_start(
    store: Store, context: Context, read: Read, partition: PartitionDefinition, claimed: ClaimedTask
) -> None:
    """Sets the read's slice, and for a changes-only read where it starts: the slice's position less the look-back.

    A block with no record, but a closed time or a position, keeps it in the read's slice.
    """
    read.home = cast(Values, partition.values)
    if not _is_complete(partition, claimed):
        with store.transaction(context) as tx:
            read.start = starts_from(tx, partition.dataset_id, partition.position)


def fenced_clean_up(store: Store, context: Context, task: RunningTask, read_id: UUID) -> bool:
    """Cleans up the read `read_id` in a transaction fenced by the task's lease; False, cleaning nothing, once lost."""
    try:
        with store.transaction(context) as tx:
            renew(tx, task.claimed, task.settings)
            clean_up_in(tx, read_id)
    except LeaseLostError:
        return False
    return True


def _taken_over(store: Store, context: Context, task: RunningTask, dataset: Dataset) -> Read | None:
    """The read the task parked for its budget, resumed; else None, what an earlier attempt left open cleaned up.

    An earlier attempt whose lease was lost leaves its versions with their lease (engine-tasks,
    decision 2); a parked read lets its lease go (`park_read`). In one transaction fenced by the
    task's lease: raises `LeaseLostError` once lost, writing nothing.
    """
    with store.transaction(context) as tx:
        renew(tx, task.claimed, task.settings)
        read = resume_parked(tx, store, context, dataset, task.claimed.id)
        if read is None:
            clean_up_in(tx, task.claimed.id)
    return read


@dataclass
class _AskingAgain:
    """How a read task's seals partway ask again for what they were not sure of, as its run's seal does (`worker.seals`).

    The questions are stored in the seal's transaction (`inbox.ask_again`); their slices' event
    seals are added in the next, and by the sweeper should the worker die between.
    """

    store: Store
    context: Context
    dataset_name: str
    asking: tuple[PushedDataset, list[UUID]] | None = None

    def keep(self, tx: Transaction, unsure: Sequence[str]) -> None:
        """Stores a trigger event for each key the seal was not sure of, where the dataset fetches by key."""
        self.asking = ask_again(tx, self.dataset_name, unsure)

    def follow_up(self) -> None:
        """Adds the event seals of the slices the questions wait in, once the seal is committed."""
        if self.asking is not None:
            with self.store.transaction(self.context) as tx:
                ensure_seal_tasks(tx, *self.asking)
            self.asking = None


def _opened(
    store: Store, context: Context, task: RunningTask, partition: PartitionDefinition, parked: Read | None
) -> Read | None:
    """The read to run: the one the task parked for its budget, or a new one; None once the task is tried again later.

    Its seals partway ask again for what they were not sure of (`_AskingAgain`). A slice with
    another read open (`_waiting`), or a database that failed, tries the task again later, spending no try; a
    database that keeps failing fails it once its errors have lasted the limit (`retry_database_error`).
    """
    try:
        read = parked
        if read is not None:
            read.frees = partial(_free, store, context)  # as a new read's (`start_task_read`)
            _set_start(store, context, read, partition, task.claimed)
        else:
            read = _started(store, context, _dataset(partition), partition, task.claimed)
        read.asks_again = _AskingAgain(store, context, partition.dataset_name)
        return read
    except ReadInProgressError as err:  # another read of the slice is open
        with store.transaction(context) as tx:
            retry(tx, task.claimed, task.settings, _waiting(tx, task, err))
        return None
    except StoreError as err:  # the database failed: tried again up to a limit in time (#202 group 1 D)
        with store.transaction(context) as tx:
            retry_database_error(tx, task.claimed, task.settings, str(err))
        return None


def _waiting(tx: Transaction, task: RunningTask, err: ReadInProgressError, said: str | None = None) -> PassingError:
    """How a read met by another open read of its slice is tried again: spending a try only where the wait may never end.

    Waiting for a read of the same way is no failure while that read may still be running. One
    open for `STUCK_AFTER_LIMITS` read time limits is stuck, so each wait for it spends a try, and
    the last fails the read, naming it and what to do (#264, convention 19). A read of the other way
    may hold the slice for good (#207): waiting for it always spends a try. `said` is the wait's
    message, where the read met the slice partway; the error's own otherwise.
    """
    if isinstance(err, OtherWayInProgressError):
        return PassingError(said or str(err), spends_try=True)
    stuck_s = STUCK_AFTER_LIMITS * task.read_time_limit_s
    found = tx.fetch_one(_OpenSince, _OPEN_SINCE, {"id": err.version_id, "stuck_s": stuck_s})
    if found is None or not found.is_stuck:
        return PassingError(said or str(err), spends_try=False)
    since = found.read_started_at.strftime("%d-%b-%Y %H:%M UTC")
    return PassingError(STUCK_READ % (err.slice_name, since, err.version_id), spends_try=True)


def run_read(store: Store, context: Context, task: RunningTask, host: Host, code: HostedCode) -> None:
    """Runs the claimed read task with the host of its package version's `code`, in the task's tenant, and ends it.

    The read is kept under the task's id, so the seal task finds it (engine-tasks, decision 2);
    versions still open under that id, left by an earlier attempt whose lease was lost, are
    cleaned up first, and a read the task parked for its budget is resumed from its cursor.

    A connection that gives the read no token fails it, or puts it off (`end_without_sign_in`).
    A slice with a read open already is tried again later, as a passing error. A host that ends
    before saying how the read ended has crashed: the read is cleaned up and the crash counted on
    the task (`end_crashed`), a third failing it. A read stopped over the time limit is tried
    again, spending its try unless it sealed part of the way (`end_attempt`). A cancel asked for ends the read at the
    next block. A read whose dataset names a budget asks for its calls (`calls_of`) and may end
    waiting for it (`end_read`). What else writing a block raises is raised; the host is then spent.
    """
    partition = partition_of_task(store, context, task.claimed)
    complete = _is_complete(partition, task.claimed)
    try:
        parked = _taken_over(store, context, task, _dataset(partition))
    except LeaseLostError:
        log.warning("task %s: given up, its lease is lost; nothing more written", task.claimed.id)
        return
    # a slice of a table dataset reads through its row's source, so it takes that source's connection (#94)
    values = connection_values(store, context, of_slice(partition.definition, partition.values), task.sign_in_kit)
    if not isinstance(values, TaskValues):  # its connection gave it no token
        with store.transaction(context) as tx:
            if parked is not None:  # kept for the next claim, as the budget's wait left it (adversarial round 1)
                park_read(tx, parked.read_id)
            end_without_sign_in(tx, task, values)
        return
    read = _opened(store, context, task, partition, parked)
    if read is None:
        return
    host.process.lines_logged = 0  # the host's output is capped per task, so a later task's crash is still logged
    calls = calls_of(store, context, task.claimed)
    ending = _listed(store, context, task, (host, code, partition), read, values, calls)
    checks = Checks(store, context, task.claimed, task.settings, task.sign_in_kit, host, code, partition, calls)
    checked = _checked(checks, read, ending) if complete and ending.outcome == "done" else Checked(ending)
    if isinstance(checked.ending, ReadEnding):
        handed = checked.handed or values.handed
        end_read(
            store,
            context,
            task,
            read,
            checked.ending,
            handed,
            started_at=partition.position,
            resumable=not _lists_all(task.claimed),
            got_on=checked.got_on,
        )
        return
    with store.transaction(context) as tx:  # a check's connection gave it no token: the read is kept for the next try
        park_read(tx, read.read_id)
        end_without_sign_in(tx, task, checked.ending)


def _listed(  # noqa: PLR0913  # where it runs, the task, what reads it, its read, its connection's values, its calls
    store: Store,
    context: Context,
    task: RunningTask,
    hosted: tuple[Host, HostedCode, PartitionDefinition],
    read: Read,
    values: TaskValues,
    calls: Calls | None,
) -> ReadEnding:
    """The read of the source through the host, from its start or its cursor; done at once for a list that had ended.

    A complete read said done before its last block fails: a seal would take the unseen keys as gone.
    """
    host, code, partition = hosted
    if read.list_asked is not None:
        return ReadEnding("done", complete=True)
    try:
        ending = session.run_read(
            host.process,
            task.claimed,
            task.settings,
            read,
            _request(code, partition, _handed_start(read), values, task.claimed),
            checks_of_read(partition, cast(Way, read.way)),
            PinnedLookups(store, context, partition.package, lookups.of_read(task.claimed.id)),
            TaskLogLines(store, context, task.claimed),
            calls,
        )
    except BaseException:
        host.stop("protocol")  # it waits for an answer to a block that was not written
        fenced_clean_up(store, context, task, read.read_id)  # none once another worker reads under the task's id
        raise
    if ending.crash is not None or host.process.stopped_for is not None:
        host.is_spent = True  # it ended, or the session stopped it
    if ending.outcome == "done" and _is_complete(partition, task.claimed) and not ending.complete:
        ending = replace(ending, outcome="lasting", reason=INCOMPLETE)
    return ending


def _checked(checks: Checks, read: Read, ending: ReadEnding) -> Checked:
    """A complete read's checks of what its list lacked, once its list ended (newest-version-wins, design decision 7).

    An empty list is refused by the seal before any check, unless the dataset allows one. A source
    that can't fetch by key checks nothing: the missing records are counted and kept. A lease
    lost while the checks write raises `LeaseLostError`, a store error: the supervisor gives the task up.
    """
    if read.list_asked is None and read.counts().records_read == 0 and not read.dataset.allows_empty:
        return Checked(ending)
    if not can_fetch(checks.partition):
        count_missing(checks, read)
        return Checked(ending)
    return check_missing(checks, read)
