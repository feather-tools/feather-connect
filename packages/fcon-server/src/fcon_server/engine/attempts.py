"""Ending an attempt (engine-core design decisions 1 and 3): the claim's last write, fenced by its token.

Called by a worker's supervisor (#45) in the transaction that writes the task's effect, so the
effect and the end commit together, or roll back together when the lease was lost. An attempt
that ends with an outcome leaves one row in `fcon.task_attempt` and clears the claim count
(#42 round 3 fix 4). No audit record (ADR 0030).
"""

import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Literal
from uuid import UUID

from fcon_server.data.reading import ReadCounts
from fcon_server.engine import ENGINE
from fcon_server.engine.claims import ClaimedTask
from fcon_server.engine.errors import LeaseLostError
from fcon_server.engine.runs import finish_run, lock_run, run_held_open
from fcon_server.engine.settings import Settings
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class PassingError:
    """An error the other system may not give again (a timeout, too many requests, a 5xx), as the connector classed it.

    `retry_after` is how long the other system asked to be left alone, when it said (#42 point 4).
    `spends_try` is false for a wait that is no failure, and for a read stopped over its time limit
    whose next try starts further on (issue 179): it waits as a retry does, but its try is not spent.
    """

    message: str
    retry_after: timedelta | None = None
    spends_try: bool = True


@dataclass(frozen=True)
class LastingError:
    """An error that trying again won't change (a refused sign-in, an invalid record, a 4xx), as the connector classed it.

    The supervisor (#45) also ends a task with one when its package host crashed for the third
    time on it (#42 point 8): it counts the crashes.
    """

    message: str


@dataclass(frozen=True)
class _Ended:
    """The ended task's id, as the write gives it back."""

    task_id: UUID


# Every ending, in one statement: the fenced update sets the task's new state, clears its claim
# count, spends `tries` tries and, given a `wait`, sets its "not before" that long after the
# database's clock (ADR 0029); the attempt's row is written from the row it gives back, so none is
# written when the token was stale. The attempt's outcome is the new state, `retried` for one back
# in the queue; its number follows the task's earlier attempts. A database error's retry keeps when its
# errors began, or starts it; any other ending clears it (#202 group 1 D).
_END = """
    WITH ended AS (
        UPDATE fcon.task
        SET state = %(state)s, claim_count = 0, tries_spent = tries_spent + %(tries)s,
            not_before = coalesce(statement_timestamp() + %(wait)s::interval, not_before),
            database_failing_since = CASE WHEN %(database_error)s
                THEN coalesce(database_failing_since, statement_timestamp()) END,
            updated_at = %(now)s, updated_by = %(engine)s, row_version = row_version + 1
        WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND state = 'claimed' AND claim_token = %(claim_token)s
        RETURNING tenant_id, id, state
    )
    INSERT INTO fcon.task_attempt (tenant_id, id, task_id, claim_token, attempt, outcome, error_class,
        error_message, started_at, ended_at, created_at, created_by)
    SELECT ended.tenant_id, %(attempt_id)s, ended.id, %(claim_token)s,
        (SELECT count(*) + 1 FROM fcon.task_attempt AS earlier
            WHERE earlier.tenant_id = %(tenant_id)s AND earlier.task_id = ended.id),
        CASE ended.state WHEN 'queued' THEN 'retried' ELSE ended.state END,
        %(error_class)s, %(error_message)s, %(claimed_at)s, statement_timestamp(), %(now)s, %(engine)s
    FROM ended WHERE ended.tenant_id = %(tenant_id)s
    RETURNING task_id
"""


def _end(tx: Transaction, claimed: ClaimedTask, state: str, **changes: object) -> None:
    """Ends the claimed task's attempt, moving the task to `state`; `changes` sets the tries spent, wait and error.

    A plan, read or seal task's run is locked first and finished afterwards if this was its last
    open task (design decision 5). Raises `LeaseLostError` when the claim's token is no longer
    the task's: nothing is written.
    """
    run_id = run_held_open(claimed.kind, claimed.run_id)
    if run_id is not None:
        lock_run(tx, run_id)
    params = {
        "id": claimed.id,
        "claim_token": claimed.claim_token,
        "claimed_at": claimed.claimed_at,
        "attempt_id": new_id(),
        "state": state,
        "tries": 0,
        "wait": None,
        "error_class": None,
        "error_message": None,
        "database_error": False,
        "now": tx.now(),
        "engine": ENGINE,
        **changes,
    }
    if tx.fetch_one(_Ended, _END, params) is None:
        raise LeaseLostError
    if run_id is not None:
        finish_run(tx, run_id)


def finish(tx: Transaction, claimed: ClaimedTask) -> None:
    """Marks the claimed task done, with its attempt.

    Raises `LeaseLostError` when the claim's token is no longer the task's. The raise rolls back
    the caller's transaction, and with it the effect written there.
    """
    _end(tx, claimed, "done")


# A read's counts (engine-workers, design decision 7), fenced by the claim's token; `_end` then
# moves the task and its row version, in the same transaction.
_READ_COUNTS = """
    UPDATE fcon.task
    SET records_read = %(records_read)s, records_unchanged = %(unchanged)s, records_candidate = %(candidates)s
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND state = 'claimed' AND claim_token = %(claim_token)s
"""


def finish_read(tx: Transaction, claimed: ClaimedTask, counts: ReadCounts) -> None:
    """Marks the claimed read task done, with its attempt and the read's counts.

    Raises `LeaseLostError` when the claim's token is no longer the task's: then nothing is written.
    """
    params = {"id": claimed.id, "claim_token": claimed.claim_token, **vars(counts)}
    tx.execute(_READ_COUNTS, params)
    _end(tx, claimed, "done")


def retry_wait(settings: Settings, try_number: int, jitter: float, retry_after: timedelta | None = None) -> timedelta:
    """How long the task waits before its next try, after its `try_number`th try failed with a passing error.

    The first wait doubles at each try, up to the longest wait, and is shortened by `jitter`
    (from 0 to 1) times half of it, so retries of many tasks spread out. A `retry_after` the other
    system asked for is honoured when longer, up to its cap.
    """
    doubled = settings.first_wait * 2 ** (try_number - 1)
    wait = min(doubled, settings.longest_wait) * (1 - jitter / 2)
    if retry_after is None:
        return wait
    return max(wait, min(retry_after, settings.retry_after_cap))


def retry(
    tx: Transaction,
    claimed: ClaimedTask,
    settings: Settings,
    error: PassingError,
    jitter: Callable[[], float] = random.random,
) -> Literal["queued", "failed"]:
    """Ends the claimed task's attempt on a passing error: back in the queue after its wait, or failed at its last try.

    The try is spent either way, unless the error says it spends none; the wait grows with the
    tries spent (`retry_wait`), shortened by `jitter()`, and counts from the database's clock.
    Gives the task's new state. Raises `LeaseLostError` when the claim's token is no longer the task's.
    """
    tries = 1 if error.spends_try else 0
    try_number = claimed.tries_spent + tries
    recorded = {"tries": tries, "error_class": "passing", "error_message": error.message}
    if tries and try_number >= settings.tries:
        _end(tx, claimed, "failed", **recorded)
        return "failed"
    wait = retry_wait(settings, max(try_number, 1), jitter(), error.retry_after)
    _end(tx, claimed, "queued", wait=wait, **recorded)
    return "queued"


@dataclass(frozen=True)
class _Failing:
    """How long a task's database errors have lasted, by the database's clock; none before this one."""

    lasted: timedelta


# Fenced by the claim's token, as the ending that follows it is.
_FAILING = """
    SELECT coalesce(statement_timestamp() - database_failing_since, interval '0') AS lasted FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND state = 'claimed' AND claim_token = %(claim_token)s
"""


def database_kept_failing(lasted: timedelta, message: str) -> str:
    """What a task failed for good on database errors says: how long, the last error, and what to do."""
    minutes = max(1, round(lasted.total_seconds() / 60))
    return (
        f"the database kept failing for {minutes} minutes: {message}. Check that the database runs, has room"
        " and lets the server in (docs/runbook.md, A task fails because the database kept failing); then retry"
        " a delivery, or start its flow's run again"
    )


def retry_database_error(  # noqa: PLR0913  # the task and its settings, the error, and two hooks with defaults
    tx: Transaction,
    claimed: ClaimedTask,
    settings: Settings,
    message: str,
    jitter: Callable[[], float] = random.random,
    also_failing: Callable[[str], object] = lambda _reason: None,
) -> Literal["queued", "failed"]:
    """Ends the claimed task's attempt on a database error: queued again spending no try, or failed once they lasted too long.

    The task keeps when its database errors began. It waits about as long as they have lasted so far,
    from `first_wait` to at most `longest_wait`, shortened by `jitter()`, so a short outage is ridden
    out; once they have lasted `settings.database_retry_for` it fails for good, saying what to do
    (#202 group 1 D), and `also_failing` is given that reason first, in the same transaction, for
    what must fail with it. Raises `LeaseLostError` when the claim's token is no longer the task's.
    """
    found = tx.fetch_one(_Failing, _FAILING, {"id": claimed.id, "claim_token": claimed.claim_token})
    if found is None:
        raise LeaseLostError
    if found.lasted >= settings.database_retry_for:
        reason = database_kept_failing(found.lasted, message)
        also_failing(reason)
        _end(tx, claimed, "failed", error_class="lasting", error_message=reason)
        return "failed"
    wait = min(max(found.lasted, settings.first_wait), settings.longest_wait) * (1 - jitter() / 2)
    _end(tx, claimed, "queued", wait=wait, error_class="passing", error_message=message, database_error=True)
    return "queued"


def put_off(tx: Transaction, claimed: ClaimedTask, message: str, wait: timedelta) -> None:
    """Ends the claimed task's attempt without a try spent: back in the queue after exactly `wait`, saying `message`.

    For a wait another service worked out, such as a connection's next sign-in (oauth2-tokens,
    C6), which the retry back-off would stretch. Raises `LeaseLostError` when the claim's token
    is no longer the task's.
    """
    _end(tx, claimed, "queued", wait=wait, tries=0, error_class="passing", error_message=message)


def fail(tx: Transaction, claimed: ClaimedTask, error: LastingError) -> None:
    """Ends the claimed task's attempt on a lasting error: the task fails, and stays failed until an operator retries it.

    Raises `LeaseLostError` when the claim's token is no longer the task's.
    """
    _end(tx, claimed, "failed", error_class="lasting", error_message=error.message)


@dataclass(frozen=True)
class _RerunUsed:
    """Whether a task has used its free rerun after a rejected token."""

    sign_in_rerun_used: bool


# Read and set fenced by the claim's token, as the ending that follows them is.
_RERUN_USED = """
    SELECT sign_in_rerun_used FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND state = 'claimed' AND claim_token = %(claim_token)s
"""
_USE_RERUN = """
    UPDATE fcon.task SET sign_in_rerun_used = true
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND state = 'claimed' AND claim_token = %(claim_token)s
    RETURNING sign_in_rerun_used
"""


def sign_in_rerun_used(tx: Transaction, claimed: ClaimedTask) -> bool:
    """Whether the claimed task has used its one free rerun after a rejected token (oauth2-tokens, B6).

    Kept on the task, so it holds across workers. Raises `LeaseLostError` when the claim's token
    is no longer the task's.
    """
    found = tx.fetch_one(_RerunUsed, _RERUN_USED, {"id": claimed.id, "claim_token": claimed.claim_token})
    if found is None:
        raise LeaseLostError
    return found.sign_in_rerun_used


def rerun_after_rejection(tx: Transaction, claimed: ClaimedTask, message: str) -> None:
    """Ends the claimed task's attempt after the system turned down its token: back in the queue at once, its rerun used.

    The engine's retry path, but neither a try nor a wait is spent (oauth2-tokens, design decision
    8; A7, B6); the attempt is recorded `retried` with `message` as its passing error. Raises
    `LeaseLostError` when the claim's token is no longer the task's.
    """
    if tx.fetch_one(_RerunUsed, _USE_RERUN, {"id": claimed.id, "claim_token": claimed.claim_token}) is None:
        raise LeaseLostError
    _end(tx, claimed, "queued", wait=timedelta(0), error_class="passing", error_message=message)


CRASHES_TO_FAIL = 3  # host crashes on one task before it fails (#42 point 8)
CRASHED = "its package crashed"
CRASHED_TOO_OFTEN = "its package crashed three times"


@dataclass(frozen=True)
class _Crashes:
    """A task's host crashes, counted."""

    host_crash_count: int


# The crash counted, fenced by the claim's token like the ending that follows it.
_COUNT_CRASH = """
    UPDATE fcon.task SET host_crash_count = host_crash_count + 1
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND state = 'claimed' AND claim_token = %(claim_token)s
    RETURNING host_crash_count
"""


def end_crashed(tx: Transaction, claimed: ClaimedTask, settings: Settings) -> Literal["queued", "failed"]:
    """Ends the claimed task's attempt after its package's host crashed, counting the crash on the task.

    Under `CRASHES_TO_FAIL` crashes it is a retry with a passing error, at that many the task
    fails with a lasting one (engine-workers, design decision 4). Gives the task's new state.
    Raises `LeaseLostError` when the claim's token is no longer the task's.
    """
    crashes = tx.fetch_one(_Crashes, _COUNT_CRASH, {"id": claimed.id, "claim_token": claimed.claim_token})
    if crashes is None:
        raise LeaseLostError
    if crashes.host_crash_count >= CRASHES_TO_FAIL:
        fail(tx, claimed, LastingError(CRASHED_TOO_OFTEN))
        return "failed"
    return retry(tx, claimed, settings, PassingError(CRASHED))


def finish_cancelled(tx: Transaction, claimed: ClaimedTask) -> None:
    """Ends the claimed task's attempt as cancelled, at a block boundary after its renewal reported a cancel asked for.

    Raises `LeaseLostError` when the claim's token is no longer the task's.
    """
    _end(tx, claimed, "cancelled")
