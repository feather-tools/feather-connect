"""A hosted seal task's effect, run by a worker hosting its package (events-and-readiness, design decisions 3 and 4).

The seal task of a pushed slice seals its waiting events, in order (a task pinned to a version that
can't fetch, once the version in force can, takes none: it ends done, and the slice's next seal, of
the version in force, takes them):

1. what an earlier attempt of the task left open is cleaned up (a worker that died mid-fetch);
2. a changes-only read is started under the task's id and its version of the slice opened at
   once: the slice's read lock of the way `fetch` where the dataset's definition in force fetches
   by key, else `read` (newest-version-wins, decision 5), so a second seal of the slice waits (tried
   again, no failure) until this one ends, and a key's events are never sealed out of order; a
   read of that way no seal will take (a failed seal's, an ended run's) is cleaned up first;
3. the slice's events an earlier attempt left claimed are taken back; while a flow reading the
   dataset is on, its events are claimed row by row (`fcon_server.events.claims`), with the task's claim
   token and an expiry of the seal's time limit (at least the dataset's `fetch-time-limit`) plus
   a minute; none claimed, the read
   is cleaned up and the task ends done; the host is handed the keys to fetch, every key where
   the dataset's definition in force fetches by key, however its events were stored, else the full
   events' records (each key's newest, unless older than the one kept) (newest-version-wins,
   decision 6); its blocks are written fenced by the task's token, as any read's
   (`hosting.session.run_read`);
4. one transaction, held to the seal's time limit: the run locked, the claim checked (a lost claim
   rolls it all back), the read sealed (`seal_in`, which makes the deliveries), the events marked
   (those of a record the seal was not sure of tried again, as a failed fetch's, and set aside once
   the dataset's `retry-for` has passed: newest-version-wins, decision 4), a force push's records
   answered unchanged sent again to the routes it ticked (`syncing.forcing`; sync-by-id, decision 4),
   each sealed key's mark moved, the task ended done, and the slice's next seal task added while
   events of it wait.

A read that does not end done is cleaned up and its events given back, in the transaction that
ends the attempt as a read task's would (`reads.end_attempt`), so a seal that fails for good never
holds its slice.
A pushed dataset whose connection signs in with OAuth2 gets its side's token once its events are
claimed, before its host starts: with none, the read is cleaned up and the events given back
untried, then the task failed, lasting, or put off, spending no try (oauth2-tokens, design
decision 6). A fetch batch that raised leaves its keys unanswered: set aside at once when it failed for good
(`fc.Fail`, a programming error), else tried once more, waiting the schedule's wait or the
source's `fc.Retry(after=...)` when longer (the owner, 18-Dec-2026). A fetch is stopped past the
dataset's `fetch-time-limit` for each batch of keys: the seal then ends done, each key's events
tried once more, as a key left unanswered.
A pushed dataset that names a budget asks for its fetch's calls through the session: a fetch that
reaches a limit gives its events back untried, its read cleaned up, and parks the task waiting for
the budget, as the slice's one open event seal (call-budgets, design decision 6).
Log lines name counts, the task, its tenant and the dataset, never a key or a record.
"""

import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import cast
from uuid import UUID

from fcon_sdk.core.partitions import Values
from fcon_server import budgets
from fcon_server.budgets.windows import hold
from fcon_server.catalog.recording import hold_catalog
from fcon_server.connections.for_tasks import TaskValues
from fcon_server.connections.named import of_slice
from fcon_server.connections.tokens import HandedToken, Rejection, SignInFailed, WaitForSignIn
from fcon_server.data import lookups
from fcon_server.data.lookups import PinnedLookups
from fcon_server.data.reading import Read, clean_up_in
from fcon_server.data.sealing import seal_in
from fcon_server.data.versions import OtherWayInProgressError, ReadInProgressError, Way
from fcon_server.engine.attempts import PassingError, finish, finish_cancelled, retry, sign_in_rerun_used
from fcon_server.engine.claims import ClaimedTask
from fcon_server.engine.errors import LeaseLostError
from fcon_server.engine.leases import renew
from fcon_server.engine.runs import lock_run
from fcon_server.events.claims import (
    NO_LONGER_IN_CODE,
    Chosen,
    ClaimedEvent,
    Sealed,
    chosen,
    claim_events,
    has_events_left,
    keep_newest,
    kept_marks,
    mark_sealed,
    next_wait,
    refused_by_other_way,
    release_earlier_claims,
    release_events,
    set_aside_no_longer_pushed,
    still_held,
)
from fcon_server.events.inbox import (
    SEAL_AT,
    SEAL_EVERY,
    NotPushedError,
    ensure_seal_tasks,
    is_flow_on,
    pushed_dataset,
)
from fcon_server.hosting import session
from fcon_server.hosting.session import DatasetChecks, LogLine, ReadEnding, ReadRequest
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store, Transaction
from fcon_server.syncing.forcing import force_push
from fcon_server.worker.checks import can_fetch
from fcon_server.worker.dataset_settings import FetchSettings, fetch_settings
from fcon_server.worker.definitions import PartitionDefinition, dataset_of
from fcon_server.worker.handing import connection_values
from fcon_server.worker.hosts import Host, HostedCode, stopped_past
from fcon_server.worker.log_lines import TaskLogLines
from fcon_server.worker.reads import (
    TOKEN_REJECTED,
    RunningTask,
    calls_of,
    end_attempt,
    end_rejected,
    end_without_sign_in,
    fenced_clean_up,
    fetches_in_force,
    is_given_up,
    partition_of_task,
    rejection_of,
    start_task_read,
)
from fcon_server.worker.supervised import limit_time

log = logging.getLogger("fcon.worker")

CLAIM_MARGIN = timedelta(minutes=1)  # an event's claim outlives the seal's time limit by this much (decision 4)
SIGNED_OUT_WAIT = timedelta(minutes=1)  # the next seal after a failed sign-in starts no sooner (Codex review)


@dataclass(frozen=True)
class _Claim:
    """What the task claimed: the events, what goes to the host, and the dataset's fetch settings."""

    events: list[ClaimedEvent]
    chosen: Chosen
    settings: FetchSettings


def _claimed(  # noqa: PLR0913  # where it runs, the task, its slice, the seal's limit, whether to fetch
    store: Store, context: Context, task: RunningTask, partition: PartitionDefinition, seal: timedelta, *, fetches: bool
) -> _Claim:
    """Claims the slice's events, fenced by the task's lease, and decides what goes to the host.

    Every event is fetched by its key where the dataset's definition in force `fetches` (`chosen`).
    Events an earlier attempt left claimed are taken back first: the seal holds the slice's read lock.
    None is claimed when no flow reading the dataset is switched on any more: its events wait.
    The claim lasts as long as the seal may run, `seal` being its time limit, and at least the
    dataset's fetch time limit, plus `CLAIM_MARGIN`: no other seal takes the events meanwhile.
    """
    claimed = task.claimed
    with store.transaction(context) as tx:
        renew(tx, claimed, task.settings)
        settings = fetch_settings(tx, partition.dataset_id)
        expiry = max(seal, settings.time_limit) + CLAIM_MARGIN
        lost = release_earlier_claims(tx, _partition_id(claimed.partition_id), claimed.claim_token)
        if lost:
            log.warning(
                "event seal task %s of tenant %s: %d events set aside, their seals lost",
                claimed.id,
                claimed.tenant_id,
                lost,
            )
        if not is_flow_on(tx, partition.dataset_name):  # switched off since the task was added: its events wait
            return _Claim([], Chosen(), settings)
        limit = budgets.batch_limit(tx, claimed.id)
        most = SEAL_AT if limit is None else limit.calls * settings.batch_size
        events = claim_events(
            tx, _partition_id(claimed.partition_id), claimed.claim_token, expiry, most, fetches=fetches
        )
        full = [each.key for each in events if each.kind == "full"]
        kept = kept_marks(tx, partition.dataset_id, full)
        is_cut = len(events) == most and has_events_left(tx, _partition_id(claimed.partition_id))
    if limit is not None and most < SEAL_AT and is_cut:  # a claim at its cap with nothing left was not cut
        _note_split(store, context, claimed, f"{limit.reason}; {most} events in this seal")
    return _Claim(events, chosen(events, kept, fetches=fetches), settings)


def _note_split(store: Store, context: Context, claimed: ClaimedTask, reason: str) -> None:
    """Says in the server's log and the task's why its seal took fewer events: its budget's window (call-budgets, decision 9).

    Its fetch makes about one call a batch of keys, so a seal of at most the window's calls in
    batches can finish in one window instead of fetching the same events again in the next.
    """
    log.info("event seal task %s of tenant %s: %s", claimed.id, claimed.tenant_id, reason)
    keeper = TaskLogLines(store, context, claimed)
    keeper.keep([LogLine(keeper.now(), "INFO", budgets.LOGGER, reason)])


def _partition_id(partition_id: UUID | None) -> UUID:
    """The seal task's slice: every seal task has one."""
    assert partition_id is not None  # noqa: S101 - a seal task is added with its partition (engine-core, decision 4)
    return partition_id


def _request(code: HostedCode, partition: PartitionDefinition, claim: _Claim, values: TaskValues) -> ReadRequest:
    """What the host is handed: the package, the dataset by its name in the package, and the events or keys."""
    return ReadRequest(
        package=code.hosted.package,
        contract=code.contract,
        modules=(code.module,),
        dataset=partition.dataset_name.removeprefix(f"{partition.package}."),
        settings=values.settings,
        secrets=values.secrets,
        events=claim.chosen.events,
        fetch=claim.chosen.fetch,
        fetch_batch_size=claim.settings.batch_size,
        sign_in=values.sign_in,
    )


def _end_without_events(store: Store, context: Context, task: RunningTask, partition: PartitionDefinition) -> None:
    """Ends the task done when it claimed no event, its read cleaned up, adding the slice's next seal task while events wait."""
    with store.transaction(context) as tx:
        finish(tx, task.claimed)
        clean_up_in(tx, task.claimed.id)
        _next_task(tx, partition.dataset_name, _partition_id(task.claimed.partition_id))


def _started(
    store: Store, context: Context, task: RunningTask, partition: PartitionDefinition
) -> tuple[Read, bool] | None:
    """The seal's read, started by its way, and whether the dataset in force fetches; None once the task ended or waits.

    Its read lock of its way is taken before its events are claimed. Another seal of the slice
    running makes this one wait for it, which is no failure.
    """
    claimed = task.claimed
    fetches = _fetches_or_ended(store, context, task, partition)
    if fetches is None:
        return None
    if fetches and partition.definition.get("event_kind") != "trigger":  # pinned to a version that can't fetch
        _end_without_events(
            store, context, task, partition
        )  # the slice's next seal, of the version in force, takes them
        return None
    way: Way = "fetch" if fetches else "read"
    dataset = dataset_of(partition.dataset_id, partition.definition, partition.package_version_id)
    try:
        read = start_task_read(store, context, dataset, claimed, cast(Values, partition.values), complete=None, way=way)
    except OtherWayInProgressError:
        _end_refused(store, context, task, partition)
        return None
    except ReadInProgressError as err:  # another seal of the slice: no failure
        with store.transaction(context) as tx:
            retry(tx, claimed, task.settings, PassingError(str(err)))
        return None
    return read, fetches


def _end_refused(store: Store, context: Context, task: RunningTask, partition: PartitionDefinition) -> None:
    """Ends the task done, its read refused by a read of another way, a try counted against the slice's events.

    That read may never end, so the events hold the bound, not the task: the slice's next seal task,
    or one the sweeper adds, waits their wait and finds their tries (convention 19; #207 round 7).
    """
    partition_id = _partition_id(task.claimed.partition_id)
    with store.transaction(context) as tx:
        finish(tx, task.claimed)
        ended = refused_by_other_way(tx, partition_id, fetch_settings(tx, partition.dataset_id).retry_for)
        _next_task(tx, partition.dataset_name, partition_id)
    log.warning(
        "event seal task %s of tenant %s: a read of another way holds its slice; %d events set aside",
        task.claimed.id,
        task.claimed.tenant_id,
        ended,
    )


def _fetches_or_ended(store: Store, context: Context, task: RunningTask, partition: PartitionDefinition) -> bool | None:
    """Whether the dataset in force fetches by key; None once the task ended, the dataset no longer taking events.

    A deployment took its `pushes=` and `compare=` away: nothing will fetch its events (`_end_no_longer_pushed`).
    """
    try:
        return fetches_in_force(store, context, partition)
    except NotPushedError:
        _end_no_longer_pushed(store, context, task)
        return None


def _end_no_longer_pushed(store: Store, context: Context, task: RunningTask) -> None:
    """Ends the task done, its slice's waiting events set aside: the dataset in force no longer takes events by key.

    They end with an answer that says so, rather than wait forever (convention 19).
    """
    partition_id = _partition_id(task.claimed.partition_id)
    with store.transaction(context) as tx:
        finish(tx, task.claimed)
        ended = set_aside_no_longer_pushed(tx, partition_id)
    log.warning(
        "event seal task %s of tenant %s: the dataset no longer takes events by key; %d events set aside",
        task.claimed.id,
        task.claimed.tenant_id,
        ended,
    )


def _next_task(tx: Transaction, dataset_name: str, partition_id: UUID, at_least: timedelta = SEAL_EVERY) -> None:
    """Adds the slice's next seal task while events of it wait, starting once the first of them may be claimed.

    It starts `at_least` from now, at the soonest. Where a deployment took the dataset's webhooks and
    comparison away meanwhile, or the dataset itself, the seal stays and no task is added: any events
    still waiting are set aside, saying so, as nothing will fetch them (convention 19).
    """
    try:
        dataset = pushed_dataset(tx, dataset_name)
    except NotPushedError:
        set_aside_no_longer_pushed(tx, partition_id)
        return
    if not dataset.is_in_code:  # taken out of the code meanwhile: no seal of it will run again (#202 group 2 C)
        set_aside_no_longer_pushed(tx, partition_id, NO_LONGER_IN_CODE)
        return
    wait = next_wait(tx, partition_id, fetches=dataset.event_kind == "trigger")
    if wait is None:
        return
    ensure_seal_tasks(tx, dataset, [partition_id], max(wait, at_least))


def run_event_seal(  # noqa: PLR0913  # a hosted task's own arguments, and the seal's time limit
    store: Store, context: Context, task: RunningTask, host: Host, code: HostedCode, seal_time_limit_s: float
) -> None:
    """Runs the claimed hosted seal task of a pushed slice with the host of its package version's `code`, and ends it.

    Raises `LeaseLostError` when the claim is lost in the seal's transaction, or in that ending a
    fetch past its time limit: nothing of the seal is written, and the sweeper returns the task.
    """
    claimed = task.claimed
    partition = partition_of_task(store, context, claimed)
    if not fenced_clean_up(store, context, task, claimed.id):  # an earlier attempt's read, left by a crash
        log.warning(
            "task %s of tenant %s: given up, its lease is lost; nothing more written", claimed.id, claimed.tenant_id
        )
        return
    started = _started(store, context, task, partition)
    if started is None:
        return
    read, fetches = started
    claim = _claimed(store, context, task, partition, timedelta(seconds=seal_time_limit_s), fetches=fetches)
    if not claim.events:
        _end_without_events(store, context, task, partition)
        return
    values = connection_values(store, context, of_slice(partition.definition, partition.values), task.sign_in_kit)
    if not isinstance(values, TaskValues):  # its connection gave it no token
        _end_without_sign_in(store, context, task, partition, values)
        return
    host.process.lines_logged = 0
    try:
        with stopped_past(host, _host_time_limit_s(claim, seal_time_limit_s)):
            ending = session.run_read(
                host.process,
                claimed,
                task.settings,
                read,
                _request(code, partition, claim, values),
                DatasetChecks(fetches=can_fetch(partition)),
                PinnedLookups(store, context, partition.package, lookups.of_read(claimed.id)),
                TaskLogLines(store, context, claimed),
                calls_of(store, context, claimed),
            )
    except BaseException:
        host.stop("protocol")  # it waits for an answer to a block that was not written
        fenced_clean_up(store, context, task, read.read_id)  # none once another worker reads under the task's id
        raise
    if ending.crash is not None or host.process.stopped_for is not None:
        host.is_spent = True
    if claim.chosen.fetch is not None and ending.crash is not None and ending.crash.kind == "time_limit":
        _end_fetch_over_time(store, context, task, partition, claim)
        return
    if ending.outcome != "done":
        _end_unsealed(store, context, task, ending, (partition, claim, values.handed))
        return
    _seal(store, context, task, (partition, claim, read, ending), seal_time_limit_s)


def _host_time_limit_s(claim: _Claim, seal_time_limit_s: float) -> float:
    """How long the host may run: a fetch the dataset's `fetch-time-limit` for each batch of keys, else the seal's limit.

    The supervisor gives an event seal no limit of its own, so a fetch within its allowance is never cut
    short by the seal's (adversarial A13).
    """
    keys = claim.chosen.fetch
    if keys is None:
        return seal_time_limit_s
    batches = -(-len(keys) // claim.settings.batch_size)
    return claim.settings.time_limit.total_seconds() * batches


def _end_fetch_over_time(
    store: Store, context: Context, task: RunningTask, partition: PartitionDefinition, claim: _Claim
) -> None:
    """Ends done a seal whose fetch ran past its time limit: its read cleaned up, each key's events tried once more.

    As unanswered keys' events: back to waiting for the schedule's wait, or set aside once the
    dataset's `retry-for` has passed. Fenced by the task's token: raises `LeaseLostError`, writing nothing, once lost.
    """
    claimed = task.claimed
    partition_id = _partition_id(claimed.partition_id)
    unanswered = frozenset(claim.chosen.fetch or ())
    with store.transaction(context) as tx:
        renew(tx, claimed, task.settings)
        clean_up_in(tx, claimed.id)
        sealed = Sealed(partition.dataset_id, partition_id, claimed.claim_token, (), unanswered, frozenset())
        mark_sealed(tx, sealed, claim.settings.tries, claim.settings.retry_for)
        finish(tx, claimed)
        _next_task(tx, partition.dataset_name, partition_id)
    log.warning(
        "event seal task %s of tenant %s, dataset %s: the fetch of %d keys ran past its time limit; tried again later",
        claimed.id,
        claimed.tenant_id,
        partition.dataset_id,
        len(unanswered),
    )


def _end_unsealed(
    store: Store,
    context: Context,
    task: RunningTask,
    ending: ReadEnding,
    claimed_for: tuple[PartitionDefinition, _Claim, HandedToken | None],
) -> None:
    """Ends a seal whose read did not end done: its read cleaned up and its events given back, then as the ending says.

    A seal failed for good sets its failing key's events aside at once, so they are never sealed
    again (adversarial G2; the owner, 18-Dec-2026). A host the task crashed, or a seal failed for
    now, counts a try on each of its events, as a failed fetch does: they wait the schedule's wait,
    and are set aside at the dataset's fetch tries after a crash, or once its `retry-for` has passed
    after a failure for now, as the engine's limits would else be fresh for the slice's next seal
    task (adversarial H2, I1). A wait that is no failure (another read
    holding a slice, or the budget), a cancel, or a token the system turned down gives the events
    back untried (`_failed`): the task is then run again at once, parked for its budget, or failed
    with the side paused (oauth2-tokens, design decision 8; B4). `claimed_for` is the slice's definition, the claim, and the token the
    host was handed.

    A seal failed for good leaves its slice's next seal task added, so the events it gave back are taken again.
    One that would be queued again while that next one is already queued or waiting is cancelled for it
    instead: a slice has one such seal task at a time (review F10); one run again after its token was
    turned down hands that next one its rerun, used.

    In one transaction fenced by the task's token, so a seal that fails for good holds neither its
    slice nor its events. A lost lease, or a host stopped for no fault of the task, writes nothing:
    the sweeper returns the task, and its next claim cleans up.
    """
    claimed = task.claimed
    dataset_name = claimed_for[0].dataset_name
    handed = claimed_for[2]
    if is_given_up(task, ending):
        log.warning(
            "task %s of tenant %s: given up, nothing more written; the sweeper returns it",
            claimed.id,
            claimed.tenant_id,
        )
        return
    try:
        with store.transaction(context) as tx:
            renew(tx, claimed, task.settings)
            clean_up_in(tx, claimed.id)
            partition_id = _partition_id(claimed.partition_id)
            if _is_failure(ending):
                _failed(tx, claimed, claimed_for[:2], ending)
            else:
                release_events(tx, partition_id, claimed.claim_token)
            rejection = rejection_of(tx, task, handed) if ending.outcome == TOKEN_REJECTED else None
            if ending.waited is not None:  # its budget's windows before the next seal's row: a limit change's order
                hold(tx, ending.waited.budget)
            next_seal = _next_seal(tx, partition_id)
            if _would_queue_again(ending, rejection) and next_seal is not None:
                finish_cancelled(tx, claimed)  # the slice's next seal takes its events, as the sweeper does
                if ending.waited is not None:  # and its wait, else it runs into the full budget at once
                    budgets.hand_on(tx, claimed, next_seal, ending.waited)
                if rejection == "rerun":  # and this one's rerun with them, so a second rejection still pauses
                    tx.execute(_NEXT_SEAL_RERUN_USED, {"partition_id": partition_id})
                _next_task(tx, dataset_name, partition_id)
            else:
                _end_attempt(tx, task, ending, rejection)
                if not _has_next_seal(tx, partition_id):  # one queued again keeps its retry wait (adversarial B4)
                    _next_task(tx, dataset_name, partition_id)
    except LeaseLostError:
        log.warning(
            "task %s of tenant %s: given up, its lease is lost; nothing more written", claimed.id, claimed.tenant_id
        )


def _end_without_sign_in(
    store: Store,
    context: Context,
    task: RunningTask,
    partition: PartitionDefinition,
    outcome: SignInFailed | WaitForSignIn,
) -> None:
    """Ends a seal whose connection gave it no token: read cleaned up, events given back untried, task failed or put off.

    A failed one leaves its slice's next seal task added, as a seal failed for good does, starting
    in a minute at the soonest, so a sign-in failing for a while is not tried every few seconds
    (Codex review). One to put off while that next one is already queued or waiting is cancelled
    for it instead: a slice has one such seal task at a time. In one transaction fenced by the
    task's token; a lost lease writes nothing.
    """
    claimed = task.claimed
    partition_id = _partition_id(claimed.partition_id)
    try:
        with store.transaction(context) as tx:
            renew(tx, claimed, task.settings)
            clean_up_in(tx, claimed.id)
            release_events(tx, partition_id, claimed.claim_token)
            if isinstance(outcome, WaitForSignIn) and _has_next_seal(tx, partition_id):
                if sign_in_rerun_used(
                    tx, claimed
                ):  # carried, so a second rejection still pauses (Codex review round 2)
                    tx.execute(_NEXT_SEAL_RERUN_USED, {"partition_id": partition_id})
                finish_cancelled(tx, claimed)  # the slice's next seal takes its events, and waits for the sign-in too
                return
            end_without_sign_in(tx, task, outcome)
            if not _has_next_seal(tx, partition_id):  # one put off is its slice's next seal itself
                _next_task(tx, partition.dataset_name, partition_id, SIGNED_OUT_WAIT)
    except LeaseLostError:
        log.warning(
            "task %s of tenant %s: given up, its lease is lost; nothing more written", claimed.id, claimed.tenant_id
        )


def _end_attempt(tx: Transaction, task: RunningTask, ending: ReadEnding, rejection: Rejection | None) -> None:
    """Ends the seal's attempt as a read task's would; one whose token was turned down as `rejection` says.

    One waiting for its budget is parked for it, spending no try.
    """
    if ending.waited is not None:
        waited = ending.waited
        budgets.park(
            tx,
            task.claimed,
            waited.budget,
            waited.until,
            window=waited.window,
            calls=waited.calls,
            priority=waited.priority,
            progressed=waited.progressed,
        )
    elif rejection is None:
        end_attempt(tx, task, ending, None)
    else:
        end_rejected(tx, task, rejection, ending.reason or "")


def _is_failure(ending: ReadEnding) -> bool:
    """Whether a seal's ending is a failure of its own: a crash, a lasting error, or a passing one that spends a try.

    Not a wait for another read holding a slice or for a budget, nor a cancel, nor a token turned
    down: their events go back untried.
    """
    return ending.outcome in ("crashed", "lasting") or (ending.outcome == "passing" and ending.spends_try)


def _failed(
    tx: Transaction, task: ClaimedTask, claimed_for: tuple[PartitionDefinition, _Claim], ending: ReadEnding
) -> None:
    """Marks the events of a seal that failed or crashed, as the owner decided (18-Dec-2026).

    A permanent failure (a lasting one: `fc.Fail`, a programming error, a misfit failing the
    version) sets aside at once the events of the key that failed, or every event claimed when
    that key is not known. A temporary one (`fc.Retry`, any other error, a crash) counts a try on
    every event claimed: each waits the schedule's wait, or its source's when longer, and is set
    aside with the failure once the dataset's `retry-for` has passed, or, after a crash, at its
    fetch tries.
    """
    partition, claim = claimed_for
    keys = frozenset(each.key for each in claim.events)
    is_permanent = ending.outcome == "lasting"
    if is_permanent and ending.failing_key in keys:
        keys = frozenset({ending.failing_key})
    failure = (ending.reason or "") if ending.crash is None else f"the package host crashed ({ending.crash.kind})"
    partition_id = _partition_id(task.partition_id)
    release_events(tx, partition_id, task.claim_token, keeping=keys)  # the other keys' events, untried
    sealed = Sealed(
        partition.dataset_id,
        partition_id,
        task.claim_token,
        (),
        keys,
        frozenset(),
        failure=failure,
        retry_after=ending.retry_after,
        is_permanent=is_permanent,
        is_crash=ending.crash is not None,
    )
    mark_sealed(tx, sealed, claim.settings.tries, claim.settings.retry_for)


def _would_queue_again(ending: ReadEnding, rejection: Rejection | None) -> bool:
    """Whether the ending may put the task back in the queue: a crash, a passing error, a rerun after a token turned down.

    Or a wait for its budget, which wakes it later. Not a cancel, a lasting error, or a token
    turned down again, which fails the task.
    """
    return ending.crash is not None or ending.outcome in ("passing", "waiting") or rejection == "rerun"


@dataclass(frozen=True)
class _NextSeal:
    """The slice's next event seal, queued or waiting."""

    id: UUID


# The slice's next event seal, never a comparison's, which takes no events (newest-version-wins,
# decision 5). Locked, waiting for a worker claiming it meanwhile, whose claim skips it while locked
# here: the seal that runs in this one's stead, and gets its rerun, is still queued or waiting when
# it is given.
_NEXT_SEAL = """
    SELECT id FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND kind = 'seal' AND partition_id = %(partition_id)s AND is_hosted
        AND state IN ('queued', 'waiting')
    FOR UPDATE
"""


# The rerun a seal turned down used, carried to the slice's next seal that runs in its stead
# (oauth2-tokens, design decision 8; B6). An engine move: no audit record.
_NEXT_SEAL_RERUN_USED = """
    UPDATE fcon.task SET sign_in_rerun_used = true
    WHERE tenant_id = %(tenant_id)s AND kind = 'seal' AND partition_id = %(partition_id)s AND is_hosted
        AND state IN ('queued', 'waiting')
"""


def _next_seal(tx: Transaction, partition_id: UUID) -> UUID | None:
    """The slice's next event seal, queued or waiting, locked till the transaction ends: the one open event seal a slice may have."""
    found = tx.fetch_one(_NextSeal, _NEXT_SEAL, {"partition_id": partition_id})
    return None if found is None else found.id


def _has_next_seal(tx: Transaction, partition_id: UUID) -> bool:
    """Whether the slice has its next event seal queued or waiting (`_next_seal`)."""
    return _next_seal(tx, partition_id) is not None


def _seal(
    store: Store,
    context: Context,
    task: RunningTask,
    done: tuple[PartitionDefinition, _Claim, Read, ReadEnding],
    time_limit_s: float,
) -> None:
    """The seal's one transaction: claim checked, read sealed, events marked, marks moved, task done, next task added."""
    partition, claim, read, ending = done
    claimed = task.claimed
    partition_id = _partition_id(claimed.partition_id)
    asked = set(claim.chosen.fetch or ()) | {each.key for each in claim.chosen.sent}  # the keys the host was given
    unanswered = frozenset(asked - ending.answered)
    invalid = {each.key: each.reason for each in ending.set_aside if each.key in asked - unanswered}
    failed = [(key, each) for each in ending.failed_fetches for key in each.keys]  # keys of fetch batches that raised
    with store.transaction(context) as tx:
        limit_time(tx, time_limit_s)
        hold_catalog(tx, partition.package)  # the definition in force stays as read till the seal commits
        if claim.chosen.events is not None and pushed_dataset(tx, partition.dataset_name).event_kind == "trigger":
            _give_back(tx, task, partition)  # fetch came in since the seal began: no event's record is sealed now
            return
        lock_run(tx, _run_of(claimed.run_id))
        if not still_held(tx, partition_id, claimed.claim_token, len(claim.events)):
            raise LeaseLostError
        results = seal_in(tx, read.dataset, read.read_id)
        version_ids = tuple(each.version_id for each in results if each.version_id is not None)
        changing = frozenset(key for each in results for key in each.unsure)  # its own event's try, no new question
        sealed = Sealed(
            partition.dataset_id,
            partition_id,
            claimed.claim_token,
            version_ids,
            unanswered | changing,
            claim.chosen.older,
            invalid,
            claim.chosen.superseded,
            failed_for_good={key: each.reason or "" for key, each in failed if each.is_permanent},
            failed_for_now={key: each.reason or "" for key, each in failed if not each.is_permanent},
            fetch_waits={key: each.retry_after for key, each in failed if each.retry_after is not None},
            changing=changing,
        )
        marked = mark_sealed(tx, sealed, claim.settings.tries, claim.settings.retry_for)
        force_push(tx, partition.dataset_id, partition_id, marked.synced_unchanged)
        kept = [each for each in claim.chosen.sent if each.key not in sealed.unanswered and each.key not in invalid]
        keep_newest(tx, partition.dataset_id, kept)
        finish(tx, claimed)
        _next_task(tx, partition.dataset_name, partition_id)
    log.info(
        "event seal task %s of tenant %s, dataset %s: %d events claimed, %d done, %d older than the one kept, "
        "%d waiting again, %d set aside",
        claimed.id,
        claimed.tenant_id,
        partition.dataset_id,
        len(claim.events),
        marked.done,
        marked.older,
        marked.waiting,
        marked.set_aside,
    )


def _give_back(tx: Transaction, task: RunningTask, partition: PartitionDefinition) -> None:
    """Ends done, sealing nothing, a seal that would seal events' records where the definition in force now fetches.

    Its read is cleaned up and its events given back untried, for the slice's next seal, of the
    version in force, to fetch (newest-version-wins, decision 6). Fenced by the task's token.
    """
    claimed = task.claimed
    partition_id = _partition_id(claimed.partition_id)
    clean_up_in(tx, claimed.id)
    release_events(tx, partition_id, claimed.claim_token)
    finish(tx, claimed)
    _next_task(tx, partition.dataset_name, partition_id)
    log.info(
        "event seal task %s of tenant %s, dataset %s: the dataset fetches by key now; its events are given back",
        claimed.id,
        claimed.tenant_id,
        partition.dataset_id,
    )


def _run_of(run_id: UUID | None) -> UUID:
    """The seal task's run: every seal task has one."""
    assert run_id is not None  # noqa: S101 - a seal task is added to its run (engine-core, decision 4)
    return run_id
