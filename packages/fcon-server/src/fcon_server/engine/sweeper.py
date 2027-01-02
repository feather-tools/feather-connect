"""The sweeper's jobs (engine-core tasks 8.1 to 8.3; #42 round 3): backstops for a worker that died or a wake missed, closing days.

And setting aside child records whose parent never came within their route's wait limit (#209),
adding the seal tasks missing for pushed slices whose events wait (events-and-readiness, task 3.5),
and removing registry uploads left incomplete for a day (package-registry, design decision 8),
audited and logged under `fcon.registry` (`fcon_server.registry.sweeping`), and finishing the
installs a worker answered that no one waited for (package-install, design decision 3).

The scheduler's leader (#44) runs each job now and then. A job scans every tenant through the
store's one way across tenants (`across_tenants`, ADR 0030), then writes each row it found in a
transaction of that row's tenant, so the tenant comes from the job (convention 11). Every write
rechecks what the scan saw, so a job is safe to run twice, or beside a worker. A row whose write
fails is logged and left for the next sweep, so it never holds up the rows after it. The engine's
own moves: `system:engine`, no audit record; one log line under `fcon.engine` per action, never a
token.
"""

import logging
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import LiteralString
from uuid import UUID
from zoneinfo import ZoneInfoNotFoundError

from fcon_server.delivery.ledger import StateMoveError
from fcon_server.delivery.parents import expire_waiting_children
from fcon_server.delivery.recording import WORKER_DIED, fail_unstarted
from fcon_server.engine import ENGINE
from fcon_server.engine.runs import close_day_run, finish_run, lock_run, run_held_open
from fcon_server.engine.waits import wake_unchanged
from fcon_server.events.claims import NO_LONGER_IN_CODE, set_aside_no_longer_pushed
from fcon_server.events.inbox import NotPushedError, ensure_seal_tasks, pushed_dataset
from fcon_server.registry.installing import finish_install
from fcon_server.registry.sweeping import remove_stale_file, remove_stale_version
from fcon_server.store.across_tenants import AcrossTenants
from fcon_server.store.context import Context
from fcon_server.store.errors import StoreError
from fcon_server.store.transaction import Store, Transaction

logger = logging.getLogger("fcon.engine")

CLAIMS_BEFORE_FAILING = 3  # claims with no recorded end before a task fails (#42 round 3 fix 4)

# What one row's write can fail with: the store's errors, which every database error becomes, and
# a day's run's time zone the database takes but Python doesn't know (a bad one raises ValueError).
# Anything else is a bug, and stops the sweep.
# A pushed dataset no longer in the catalog, or no longer fed by events, raises LookupError or NotPushedError.
_ROW_ERRORS = (StoreError, ValueError, ZoneInfoNotFoundError, LookupError, NotPushedError)


@dataclass(frozen=True)
class _ExpiredLease:
    """A claimed task whose lease ended, as the scan found it, with the token of its claim."""

    tenant_id: str
    id: UUID
    kind: str
    run_id: UUID | None
    claim_token: UUID = field(repr=False)  # never in a log line (design § Threats)


@dataclass(frozen=True)
class _Reclaimed:
    """A reclaimed task's new state, whether its cancel was asked for, and its delivery, for a deliver task."""

    state: str
    is_cancel_requested: bool
    delivery_id: UUID | None = None


@dataclass(frozen=True)
class _MissedWake:
    """A waiting task whose condition is met, as the scan found it."""

    tenant_id: str
    id: UUID
    kind: str
    run_id: UUID | None


@dataclass(frozen=True)
class _DayRun:
    """A day's run whose day has ended, as the scan found it."""

    tenant_id: str
    id: UUID


@dataclass(frozen=True)
class _Moved:
    """The task's state after the sweeper's move."""

    state: str


# Fenced by the scanned token and rechecked as still expired, so a task finished, or claimed
# again, since the scan is left as it is. A task whose cancel was asked for is cancelled, as its
# worker would have ended it. The claim count is kept: it is what fails a task that kills its
# worker every time. An event seal (hosted) whose slice has its next event seal queued or waiting
# is cancelled for it: a slice has one of each kind at a time, and the next one cleans up what this
# one left open and takes its events (`worker.event_seals`), so neither waits for the other. A
# batch seal never is: it seals only its own run's reads, which the next one would never seal.
_RECLAIM = """
    UPDATE fcon.task AS task
    SET state = CASE
            WHEN is_cancel_requested THEN 'cancelled'
            WHEN claim_count >= %(claims_before_failing)s THEN 'failed'
            WHEN kind = 'seal' AND is_hosted AND EXISTS (
                SELECT FROM fcon.task AS next
                WHERE next.tenant_id = %(tenant_id)s AND next.partition_id = task.partition_id
                    AND next.kind = 'seal' AND next.is_hosted AND next.state IN ('queued', 'waiting')
            ) THEN 'cancelled'
            ELSE 'queued'
        END,
        updated_at = %(now)s, updated_by = %(engine)s, row_version = row_version + 1
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND state = 'claimed' AND claim_token = %(claim_token)s
        AND lease_ends_at < statement_timestamp()
        AND NOT (claim_count >= %(claims_before_failing)s AND EXISTS (  -- left claimed while its attempt's lease runs
            SELECT FROM fcon.delivery_attempt AS attempt
            WHERE attempt.tenant_id = %(tenant_id)s AND attempt.delivery_id = task.delivery_id
                AND attempt.state = 'running' AND attempt.lease_ends_at > statement_timestamp()
        ))
    RETURNING state, is_cancel_requested, delivery_id
"""


# A missed wake, rechecking its scan's condition (`across_tenants`) in the task's tenant, so a task
# woken, or waiting for something else, since the scan is left as it is.
_WAKE_RUN = """
    UPDATE fcon.task AS plan
    SET state = 'queued', waiting_reason = NULL,
        updated_at = %(now)s, updated_by = %(engine)s, row_version = plan.row_version + 1
    WHERE plan.tenant_id = %(tenant_id)s AND plan.id = %(id)s AND plan.state = 'waiting'
        AND plan.waiting_reason = 'predecessor'
        AND EXISTS (
            SELECT FROM fcon.run AS run
            WHERE run.tenant_id = %(tenant_id)s AND run.id = plan.run_id AND run.state = 'queued'
                AND NOT EXISTS (
                    SELECT FROM fcon.run AS earlier
                    WHERE earlier.tenant_id = %(tenant_id)s AND earlier.flow_id = run.flow_id
                        AND earlier.slice IS NOT DISTINCT FROM run.slice AND earlier.is_comparison = run.is_comparison
                        AND (earlier.state = 'running'
                            OR (earlier.state = 'queued' AND (earlier.created_at, earlier.id) < (run.created_at, run.id)))
                )
        )
    RETURNING plan.state
"""


@contextmanager
def _in_tenant(store: Store, sweeper: Context, tenant_id: str) -> Generator[Transaction]:
    """A transaction of the sweep's context with the found row's tenant: the tenant comes from the job."""
    with store.transaction(replace(sweeper, tenant_id=tenant_id)) as tx:
        yield tx


@contextmanager
def _logged_and_skipped(row: str) -> Generator[None]:
    """Logs a warning naming `row` (its tenant, run, task and kind) when its write fails, and lets the sweep go on.

    Wraps the row's whole transaction, which has rolled back by then; the row is tried again at
    the next sweep. The error's own message names no token: the store's never do.
    """
    try:
        yield
    except _ROW_ERRORS as err:
        logger.warning("%s: not swept, tried again next time: %s: %s", row, type(err).__name__, err)


def _scan[R](store: Store, sweeper: Context, row: type[R], statement: AcrossTenants) -> list[R]:
    """The rows the cross-tenant scan `statement` finds, read in a transaction of the sweep's context.

    Every scan is given the store's clock time as `now`, for one that decides by the application's clock.
    """
    with store.transaction(sweeper) as tx:
        return tx.fetch_across_tenants(row, statement, {"now": tx.now()})


def _engine_move(tx: Transaction, statement: LiteralString, **params: object) -> _Moved | None:
    """Runs one of the sweeper's fenced moves by the engine at the store's time; gives the task's new state, or None."""
    return tx.fetch_one(_Moved, statement, {**params, "now": tx.now(), "engine": ENGINE})


def reclaim_expired_leases(store: Store, sweeper: Context) -> None:
    """Puts every claimed task whose lease has ended back in the queue, or fails it at its third claim with no end.

    A task whose cancel was asked for is cancelled instead, and so is an event seal whose slice has
    its next seal task queued or waiting, which takes its work over.

    `sweeper` is the sweep's context: the scan runs in it, and each task's reclaim in it with the
    task's tenant. A lost lease spends no try and writes no attempt (#42 round 3).
    """
    for lease in _scan(store, sweeper, _ExpiredLease, "expired_leases"):
        row = f"tenant {lease.tenant_id}: {lease.kind} task {lease.id} of run {lease.run_id}"
        with _logged_and_skipped(row), _in_tenant(store, sweeper, lease.tenant_id) as tx:
            _reclaim(tx, lease)


def _reclaim(tx: Transaction, lease: _ExpiredLease) -> None:
    """Reclaims one expired lease, its run locked first and finished if the task ended (design decision 5)."""
    run_id = run_held_open(lease.kind, lease.run_id)
    if run_id is not None:
        lock_run(tx, run_id)
    params = {"id": lease.id, "claim_token": lease.claim_token, "claims_before_failing": CLAIMS_BEFORE_FAILING}
    reclaimed = tx.fetch_one(_Reclaimed, _RECLAIM, params | {"now": tx.now(), "engine": ENGINE})
    if reclaimed is None:
        return
    named = (lease.tenant_id, lease.kind, lease.id, lease.run_id)
    if reclaimed.state == "queued":
        logger.info("tenant %s: %s task %s of run %s: lease expired, queued again", *named)
        return
    if reclaimed.state == "cancelled" and reclaimed.is_cancel_requested:
        logger.info("tenant %s: %s task %s of run %s: lease expired, cancelled as asked", *named)
    elif reclaimed.state == "cancelled":
        logger.info("tenant %s: %s task %s of run %s: lease expired, cancelled for its slice's next seal", *named)
    else:
        logger.warning(
            "tenant %s: %s task %s of run %s: lease expired, failed after %d claims with no recorded end",
            *named,
            CLAIMS_BEFORE_FAILING,
        )
        if reclaimed.delivery_id is not None:
            _fail_delivery(tx, lease.tenant_id, reclaimed.delivery_id)
    if run_id is not None:
        finish_run(tx, run_id)


def _fail_delivery(tx: Transaction, tenant_id: str, delivery_id: UUID) -> None:
    """Fails the delivery of a deliver task the reclaim failed, so it holds its slice no more (#202 group 2 B).

    One still to go fails, saying what happened and what to do; an undo stays reversing, saying it is
    stuck. One that has ended, or that another sender holds, is left as it is.
    """
    try:
        fail_unstarted(tx, delivery_id, WORKER_DIED)
    except StateMoveError as err:
        logger.info("tenant %s: delivery %s left as it is: %s", tenant_id, delivery_id, err)
    else:
        logger.warning("tenant %s: delivery %s failed with its task: %s", tenant_id, delivery_id, WORKER_DIED)


def catch_missed_wakes(store: Store, sweeper: Context) -> None:
    """Wakes each flow's oldest queued run with none before it.

    The transaction that ends the earlier run wakes the next; this is the backstop for one that
    missed it (design decision 5). `sweeper` is the sweep's context, as for the reclaim.
    """
    for missed in _scan(store, sweeper, _MissedWake, "missed_run_wakes"):
        row = f"tenant {missed.tenant_id}: {missed.kind} task {missed.id} of run {missed.run_id}"
        woken = None
        with _logged_and_skipped(row), _in_tenant(store, sweeper, missed.tenant_id) as tx:
            woken = _engine_move(tx, _WAKE_RUN, id=missed.id)
        if woken is not None:
            logger.info("%s: missed wake caught, queued again", row)


@dataclass(frozen=True)
class _ParkedTask:
    """A task parked for its predecessor that nothing holds up now, as the scan found it."""

    tenant_id: str
    id: UUID
    row_version: int


def wake_missed_deliveries(store: Store, sweeper: Context) -> None:
    """Wakes each deliver task parked behind an earlier delivery that no longer holds it up.

    The transaction that ends the delivery in front wakes the next (`deliver_tasks.wake_next`); this is the
    safety net for one that missed it (#254). `sweeper` is the sweep's context, as for the reclaim.
    """
    for parked in _scan(store, sweeper, _ParkedTask, "missed_delivery_wakes"):
        row = f"tenant {parked.tenant_id}: deliver task {parked.id}"
        with _logged_and_skipped(row), _in_tenant(store, sweeper, parked.tenant_id) as tx:
            wake_unchanged(tx, parked.id, parked.row_version)  # one that ran and parked again since is left
        logger.info("%s: missed wake caught, queued again", row)


def close_ended_day_runs(store: Store, sweeper: Context) -> None:
    """Closes every day's run whose day has ended in its flow's time zone and none of whose seal tasks is open.

    `close_day_run` closes each, failed if a plan, read or seal task failed, and logs it; one whose seal
    tasks are still open is left running for a later sweep. `sweeper` is the sweep's context, as
    for the reclaim.
    """
    for run in _scan(store, sweeper, _DayRun, "ended_day_runs"):
        with (
            _logged_and_skipped(f"tenant {run.tenant_id}: day's run {run.id}"),
            _in_tenant(store, sweeper, run.tenant_id) as tx,
        ):
            close_day_run(tx, run.id)


@dataclass(frozen=True)
class _WaitingSlice:
    """A pushed slice with events ready to seal and no seal task open, as the scan found it."""

    tenant_id: str
    dataset_name: str
    partition_id: UUID


@dataclass(frozen=True)
class _ChildRoute:
    """A child route with records waiting for their parent, as the scan found it."""

    tenant_id: str
    route_id: UUID


def set_aside_orphaned_children(store: Store, sweeper: Context) -> None:
    """Sets aside, as "parent missing", every child record waiting for its parent longer than its route's wait limit.

    Without it a child whose parent never comes would wait for ever (convention 19). Each route in a
    transaction of its tenant (`parents.expire_waiting_children`, which checks the limit and
    what is on its way). `sweeper` is the sweep's context, as for the reclaim.
    """
    for found in _scan(store, sweeper, _ChildRoute, "children_waiting_for_parents"):
        row = f"tenant {found.tenant_id}: route {found.route_id}"
        with _logged_and_skipped(row), _in_tenant(store, sweeper, found.tenant_id) as tx:
            expired = expire_waiting_children(tx, found.route_id)
            if expired:
                logger.info("%s: %d records set aside, their parent missing past the route's wait limit", row, expired)


def add_missing_seal_tasks(store: Store, sweeper: Context) -> None:
    """Adds the seal task of every pushed slice whose events wait with none open, when its flow is on.

    A switched-off flow's events wait with no task (issue 42 round 3); once it is on again, this
    adds their task. Those of a dataset that no longer takes events by key, or is no longer in the code, are set aside, saying so. It is also the backstop for a seal task lost while events still wait.
    `sweeper` is the sweep's context, as for the reclaim.
    """
    for found in _scan(store, sweeper, _WaitingSlice, "missing_seal_tasks"):
        row = f"tenant {found.tenant_id}: slice {found.partition_id} of {found.dataset_name}"
        with _logged_and_skipped(row), _in_tenant(store, sweeper, found.tenant_id) as tx:
            try:
                dataset = pushed_dataset(tx, found.dataset_name)
            except NotPushedError:
                ended = set_aside_no_longer_pushed(tx, found.partition_id)
                logger.info("%s: %d events set aside: the dataset no longer takes events", row, ended)
                continue
            if not dataset.is_in_code:  # no flow of it will run again (#202 group 2 C)
                ended = set_aside_no_longer_pushed(tx, found.partition_id, NO_LONGER_IN_CODE)
                logger.info("%s: %d events set aside: the dataset is no longer in the code", row, ended)
                continue
            ensure_seal_tasks(tx, dataset, [found.partition_id])
        logger.info("%s: events waiting with no seal task; its seal task is added while its flow is on", row)


@dataclass(frozen=True)
class _IncompleteVersion:
    """A registry version left incomplete for a day, as the scan found it."""

    tenant_id: str
    id: UUID
    package: str
    version: str


@dataclass(frozen=True)
class _IncompleteFile:
    """A registry file left incomplete for a day, named by no version, as the scan found it."""

    tenant_id: str
    sha256: str


def remove_incomplete_uploads(store: Store, sweeper: Context) -> None:
    """Removes every registry version, and every stored file, left incomplete for more than a day.

    Each in a transaction of its own in its tenant, rechecked there (`fcon_server.registry.sweeping`),
    audited as the sweep's context, and logged under `fcon.registry`. `sweeper` is the sweep's
    context, as for the reclaim.
    """
    for version in _scan(store, sweeper, _IncompleteVersion, "incomplete_versions"):
        row = f"tenant {version.tenant_id}: {version.package} {version.version}"
        with _logged_and_skipped(row), _in_tenant(store, sweeper, version.tenant_id) as tx:
            remove_stale_version(tx, version.id, row)
    for file in _scan(store, sweeper, _IncompleteFile, "incomplete_files"):
        row = f"tenant {file.tenant_id}: file {file.sha256}"
        with _logged_and_skipped(row), _in_tenant(store, sweeper, file.tenant_id) as tx:
            remove_stale_file(tx, file.sha256, row)


@dataclass(frozen=True)
class _AnsweredInstall:
    """An install a worker answered, as the scan finds it."""

    tenant_id: str
    id: UUID


def finish_answered_installs(store: Store, sweeper: Context) -> None:
    """Finishes every install a worker answered, in its tenant, as the install route would (`finish_install`).

    Each is locked and rechecked there, so one the route finished meanwhile is left as it is.
    `sweeper` is the sweep's context, as for the reclaim.
    """
    for request in _scan(store, sweeper, _AnsweredInstall, "answered_installs"):
        with _logged_and_skipped(f"tenant {request.tenant_id}: install request {request.id}"):
            finish_install(store, replace(sweeper, tenant_id=request.tenant_id), request.id)
