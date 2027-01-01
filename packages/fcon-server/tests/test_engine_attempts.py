"""Ending an attempt (engine-core tasks 4.1 to 4.6, design decisions 1, 3 and 7).

A claim ends with an outcome (done, retried, failed), each leaving one row in `fcon.task_attempt`
and clearing the claim count; or it waits, spending no try and leaving no attempt row. Each move
is fenced by the claim's token. Every test starts with no other tenant's task queued.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from uuid import UUID

import pytest
from server_kit import a_delivery

from fcon_server.engine.attempts import (
    LastingError,
    PassingError,
    fail,
    finish,
    rerun_after_rejection,
    retry,
    retry_database_error,
    sign_in_rerun_used,
)
from fcon_server.engine.claims import ClaimedTask, claim
from fcon_server.engine.errors import LeaseLostError
from fcon_server.engine.settings import default_settings
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.engine.waits import wait, wake
from fcon_server.store.context import Context
from fcon_server.store.errors import StoreError
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store, Transaction

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

type ForceTask = Callable[..., None]  # the `force_task` fixture

SETTINGS = default_settings()


@dataclass(frozen=True)
class TaskRow:
    state: str
    tries_spent: int
    claim_count: int
    not_before: datetime
    waiting_reason: str | None
    row_version: int


TASK_ROW = """
    SELECT state, tries_spent, claim_count, not_before, waiting_reason, row_version
    FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""


@dataclass(frozen=True)
class Attempt:
    claim_token: UUID
    attempt: int
    outcome: str
    error_class: str | None
    error_message: str | None
    started_at: datetime
    ended_at: datetime
    created_by: str


ATTEMPTS = """
    SELECT claim_token, attempt, outcome, error_class, error_message, started_at, ended_at, created_by
    FROM fcon.task_attempt WHERE tenant_id = %(tenant_id)s AND task_id = %(task_id)s ORDER BY attempt
"""


def claimed_task(store: Store, tenant: Context, flow_id: UUID) -> ClaimedTask:
    """Adds a deliver task of the flow and claims it."""
    with store.transaction(tenant) as tx:
        add_task(tx, NewTask(kind="deliver", flow_id=flow_id, package_version="1.0.0", delivery_id=a_delivery(tx)))
    with store.transaction(tenant) as tx:
        claimed = claim(tx, SETTINGS)
    assert claimed is not None
    return claimed


def read(store: Store, tenant: Context, task_id: UUID) -> TaskRow:
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(TaskRow, TASK_ROW, {"id": task_id})
    assert row is not None
    return row


def attempts(store: Store, tenant: Context, task_id: UUID) -> list[Attempt]:
    with store.transaction(tenant) as tx:
        return tx.fetch_all(Attempt, ATTEMPTS, {"task_id": task_id})


# -- done (task 4.1) ---------------------------------------------------------------


def test_a_finish_records_its_attempt_as_done(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)

    with store.transaction(tenant) as tx:
        finish(tx, claimed)

    [attempt] = attempts(store, tenant, claimed.id)
    assert (attempt.claim_token, attempt.attempt, attempt.outcome, attempt.error_class, attempt.created_by) == (
        claimed.claim_token,
        1,
        "done",
        None,
        "system:engine",
    )


def test_a_finishs_attempt_runs_from_its_claim_to_its_end(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)

    with store.transaction(tenant) as tx:
        finish(tx, claimed)

    [attempt] = attempts(store, tenant, claimed.id)
    assert claimed.claimed_at == attempt.started_at <= attempt.ended_at


def test_a_finish_clears_the_claim_count(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)

    with store.transaction(tenant) as tx:
        finish(tx, claimed)

    assert read(store, tenant, claimed.id).claim_count == 0


# -- a passing error (task 4.2) ------------------------------------------------------


def no_jitter() -> float:
    return 0.0


@dataclass(frozen=True)
class DatabaseTime:
    at: datetime


def database_time(store: Store, tenant: Context) -> datetime:
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(DatabaseTime, "SELECT statement_timestamp() AS at")
    assert row is not None
    return row.at


def test_a_retry_puts_the_task_back_in_the_queue_with_one_try_spent(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)

    with store.transaction(tenant) as tx:
        state = retry(tx, claimed, SETTINGS, PassingError("timed out"), no_jitter)

    row = read(store, tenant, claimed.id)
    assert (state, row.state, row.tries_spent, row.claim_count) == ("queued", "queued", 1, 0)


def test_a_retry_is_not_before_its_wait_by_the_databases_clock(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)
    before = database_time(store, tenant)

    with store.transaction(tenant) as tx:
        retry(tx, claimed, SETTINGS, PassingError("timed out"), no_jitter)

    after = database_time(store, tenant)
    assert before + SETTINGS.first_wait <= read(store, tenant, claimed.id).not_before <= after + SETTINGS.first_wait


def test_a_retry_honours_the_other_systems_retry_after(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)
    before = database_time(store, tenant)

    with store.transaction(tenant) as tx:
        retry(tx, claimed, SETTINGS, PassingError("too many requests", retry_after=timedelta(minutes=7)), no_jitter)

    assert read(store, tenant, claimed.id).not_before >= before + timedelta(minutes=7)


def test_a_retry_records_its_attempt_as_retried_with_the_passing_error(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)

    with store.transaction(tenant) as tx:
        retry(tx, claimed, SETTINGS, PassingError("timed out"), no_jitter)

    [attempt] = attempts(store, tenant, claimed.id)
    assert (attempt.outcome, attempt.error_class, attempt.error_message) == ("retried", "passing", "timed out")


def test_a_retry_at_the_last_try_fails_the_task(store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask):
    with store.transaction(tenant) as tx:
        task_id = add_task(
            tx, NewTask(kind="deliver", flow_id=flow_id, package_version="1.0.0", delivery_id=a_delivery(tx))
        )
    assert task_id is not None
    force_task(tenant, task_id, tries_spent=SETTINGS.tries - 1)
    with store.transaction(tenant) as tx:
        claimed = claim(tx, SETTINGS)
    assert claimed is not None

    with store.transaction(tenant) as tx:
        state = retry(tx, claimed, SETTINGS, PassingError("timed out"), no_jitter)

    [attempt] = attempts(store, tenant, claimed.id)
    assert (state, read(store, tenant, claimed.id).state, attempt.outcome) == ("failed", "failed", "failed")


# -- a database error, ridden out up to a limit in time (#202 group 1 D) ------------------------------------


@dataclass(frozen=True)
class Failing:
    database_failing_since: datetime | None


def failing_since(store: Store, tenant: Context, task_id: UUID) -> datetime | None:
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(
            Failing,
            "SELECT database_failing_since FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": task_id},
        )
    assert row is not None
    return row.database_failing_since


def claimed_again(store: Store, tenant: Context, force_task: ForceTask, task_id: UUID) -> ClaimedTask:
    force_task(tenant, task_id, not_before=database_time(store, tenant))
    with store.transaction(tenant) as tx:
        claimed = claim(tx, SETTINGS)
    assert claimed is not None
    return claimed


def test_a_database_error_queues_the_task_again_spending_no_try_and_keeps_since_when(
    store: Store, tenant: Context, flow_id: UUID
):
    claimed = claimed_task(store, tenant, flow_id)
    before = database_time(store, tenant)

    with store.transaction(tenant) as tx:
        state = retry_database_error(tx, claimed, SETTINGS, "the database failed: disk full", no_jitter)

    row = read(store, tenant, claimed.id)
    assert (state, row.state, row.tries_spent) == ("queued", "queued", 0)
    assert row.not_before >= before + SETTINGS.first_wait
    since = failing_since(store, tenant, claimed.id)
    assert since is not None
    assert since >= before


def test_a_database_error_that_goes_on_keeps_when_it_began_and_waits_as_long_as_it_has_lasted(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask
):
    claimed = claimed_task(store, tenant, flow_id)
    began = database_time(store, tenant) - timedelta(minutes=5)
    force_task(tenant, claimed.id, database_failing_since=began)

    with store.transaction(tenant) as tx:
        retry_database_error(tx, claimed, SETTINGS, "the database failed: disk full", no_jitter)

    assert failing_since(store, tenant, claimed.id) == began
    assert read(store, tenant, claimed.id).not_before >= began + timedelta(minutes=10)


def test_a_database_error_that_lasted_the_limit_fails_the_task_saying_what_to_do(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask
):
    claimed = claimed_task(store, tenant, flow_id)
    force_task(tenant, claimed.id, database_failing_since=database_time(store, tenant) - timedelta(minutes=16))
    reasons: list[str] = []

    with store.transaction(tenant) as tx:
        state = retry_database_error(tx, claimed, SETTINGS, "the database failed: disk full", no_jitter, reasons.append)

    [attempt] = attempts(store, tenant, claimed.id)
    assert (state, read(store, tenant, claimed.id).state, attempt.error_class) == ("failed", "failed", "lasting")
    assert attempt.error_message == reasons[0]
    assert attempt.error_message is not None
    assert attempt.error_message.startswith("the database kept failing for 16 minutes: the database failed: disk full")
    assert "docs/runbook.md, A task fails because the database kept failing" in attempt.error_message
    assert failing_since(store, tenant, claimed.id) is None


def test_any_other_ending_clears_when_the_database_errors_began(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask
):
    claimed = claimed_task(store, tenant, flow_id)
    with store.transaction(tenant) as tx:
        retry_database_error(tx, claimed, SETTINGS, "the database failed: disk full", no_jitter)
    again = claimed_again(store, tenant, force_task, claimed.id)

    with store.transaction(tenant) as tx:
        retry(tx, again, SETTINGS, PassingError("timed out"), no_jitter)

    assert failing_since(store, tenant, claimed.id) is None


def test_a_wait_clears_when_the_database_errors_began(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask
):
    claimed = claimed_task(store, tenant, flow_id)
    with store.transaction(tenant) as tx:
        retry_database_error(tx, claimed, SETTINGS, "the database failed: disk full", no_jitter)
    again = claimed_again(store, tenant, force_task, claimed.id)

    with store.transaction(tenant) as tx:
        wait(tx, again, "predecessor")

    assert failing_since(store, tenant, claimed.id) is None


def test_a_database_error_of_a_lost_claim_writes_nothing(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)

    with pytest.raises(LeaseLostError), store.transaction(tenant) as tx:
        retry_database_error(tx, replace(claimed, claim_token=new_id()), SETTINGS, "the database failed")

    assert read(store, tenant, claimed.id).state == "claimed"


# -- a lasting error (task 4.3) ------------------------------------------------------


def test_a_fail_ends_the_task_as_failed(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)

    with store.transaction(tenant) as tx:
        fail(tx, claimed, LastingError("the record was refused"))

    row = read(store, tenant, claimed.id)
    assert (row.state, row.claim_count) == ("failed", 0)


def test_a_fail_records_its_attempt_with_the_lasting_error(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)

    with store.transaction(tenant) as tx:
        fail(tx, claimed, LastingError("the record was refused"))

    [attempt] = attempts(store, tenant, claimed.id)
    assert (attempt.outcome, attempt.error_class, attempt.error_message) == (
        "failed",
        "lasting",
        "the record was refused",
    )


# -- the free rerun after a rejected token (oauth2-tokens, design decision 8) --------------


@dataclass(frozen=True)
class RerunUsed:
    sign_in_rerun_used: bool


def rerun_used(store: Store, tenant: Context, task_id: UUID) -> bool:
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(
            RerunUsed,
            "SELECT sign_in_rerun_used FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": task_id},
        )
    assert row is not None
    return row.sign_in_rerun_used


def test_a_rerun_puts_the_task_back_in_the_queue_spending_no_try(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)

    with store.transaction(tenant) as tx:
        rerun_after_rejection(tx, claimed, "the system turned down the access token")

    row = read(store, tenant, claimed.id)
    assert (row.state, row.tries_spent, row.claim_count) == ("queued", 0, 0)


def test_a_rerun_is_due_at_once(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)

    with store.transaction(tenant) as tx:
        rerun_after_rejection(tx, claimed, "the system turned down the access token")

    assert read(store, tenant, claimed.id).not_before <= database_time(store, tenant)


def test_a_rerun_records_its_attempt_as_retried(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)

    with store.transaction(tenant) as tx:
        rerun_after_rejection(tx, claimed, "the system turned down the access token")

    [attempt] = attempts(store, tenant, claimed.id)
    assert (attempt.outcome, attempt.error_class, attempt.error_message) == (
        "retried",
        "passing",
        "the system turned down the access token",
    )


def test_a_rerun_uses_the_tasks_allowance(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)

    with store.transaction(tenant) as tx:
        rerun_after_rejection(tx, claimed, "the system turned down the access token")

    assert rerun_used(store, tenant, claimed.id)


def test_a_task_has_its_rerun_until_it_uses_it(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)

    with store.transaction(tenant) as tx:
        assert not sign_in_rerun_used(tx, claimed)


def test_a_task_claimed_again_after_its_rerun_has_used_it(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)
    with store.transaction(tenant) as tx:
        rerun_after_rejection(tx, claimed, "the system turned down the access token")
    with store.transaction(tenant) as tx:
        again = claim(tx, SETTINGS)
    assert again is not None

    with store.transaction(tenant) as tx:
        assert sign_in_rerun_used(tx, again)


def test_a_rerun_of_a_lost_claim_writes_nothing(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)
    with store.transaction(tenant) as tx:
        finish(tx, claimed)

    with pytest.raises(StoreError), store.transaction(tenant) as tx:
        rerun_after_rejection(tx, claimed, "the system turned down the access token")

    assert not rerun_used(store, tenant, claimed.id)


def test_the_rerun_allowance_of_a_lost_claim_is_not_read(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)
    with store.transaction(tenant) as tx:
        finish(tx, claimed)

    with pytest.raises(StoreError), store.transaction(tenant) as tx:
        sign_in_rerun_used(tx, claimed)


# -- waiting and waking (task 4.4) ---------------------------------------------------


def test_a_wait_parks_the_task_with_its_reason(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)

    with store.transaction(tenant) as tx:
        wait(tx, claimed, "budget")

    row = read(store, tenant, claimed.id)
    assert (row.state, row.waiting_reason) == ("waiting", "budget")


def test_a_wait_spends_no_try(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)

    with store.transaction(tenant) as tx:
        wait(tx, claimed, "hours")

    assert read(store, tenant, claimed.id).tries_spent == 0


def test_a_wait_clears_the_claim_count(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)

    with store.transaction(tenant) as tx:
        wait(tx, claimed, "budget")

    assert read(store, tenant, claimed.id).claim_count == 0


def test_a_wait_leaves_no_attempt(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)

    with store.transaction(tenant) as tx:
        wait(tx, claimed, "hours")

    assert attempts(store, tenant, claimed.id) == []


def test_a_wake_puts_a_waiting_task_back_in_the_queue(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)
    with store.transaction(tenant) as tx:
        wait(tx, claimed, "budget")

    with store.transaction(tenant) as tx:
        wake(tx, claimed.id)

    row = read(store, tenant, claimed.id)
    assert (row.state, row.waiting_reason) == ("queued", None)


def test_a_wake_leaves_a_task_no_longer_waiting_as_it_is(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)
    with store.transaction(tenant) as tx:
        finish(tx, claimed)
    before = read(store, tenant, claimed.id)

    with store.transaction(tenant) as tx:
        wake(tx, claimed.id)

    assert read(store, tenant, claimed.id) == before


# -- moves the state table doesn't list (task 4.5) -----------------------------------

type Move = Callable[[Transaction, ClaimedTask], None]


def to_queued(tx: Transaction, claimed: ClaimedTask) -> None:
    retry(tx, claimed, SETTINGS, PassingError("timed out"), no_jitter)


def to_failed(tx: Transaction, claimed: ClaimedTask) -> None:
    fail(tx, claimed, LastingError("refused"))


def to_waiting(tx: Transaction, claimed: ClaimedTask) -> None:
    wait(tx, claimed, "budget")


MOVES: dict[str, Move] = {"done": finish, "queued": to_queued, "failed": to_failed, "waiting": to_waiting}


@pytest.mark.parametrize("ending", ["done", "failed"])
@pytest.mark.parametrize("move", MOVES)
def test_an_ended_task_goes_nowhere_else(store: Store, tenant: Context, flow_id: UUID, ending: str, move: str):
    claimed = claimed_task(store, tenant, flow_id)
    with store.transaction(tenant) as tx:
        MOVES[ending](tx, claimed)
    before = read(store, tenant, claimed.id)

    with pytest.raises(StoreError), store.transaction(tenant) as tx:
        MOVES[move](tx, claimed)

    assert read(store, tenant, claimed.id) == before
