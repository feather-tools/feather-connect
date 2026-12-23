"""Tasks parked waiting for a budget, and woken together (call-budgets design decision 8; #42 round 3).

The budget service parks a claimed task that can't get its block: waiting for the budget, spending
no try, not before the full window ends. It wakes all of a budget's waiters in one statement:
when calls are given back, and from the leader's tick for those whose window has ended. Waking,
and an operator's cancel, clear the budget the task waited for. Every test starts with no other
tenant's task queued.
"""

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from server_kit import a_delivery

from fcon_server.budgets.blocks import Granted, MustWait, NeverFits, give_back, take
from fcon_server.budgets.rules import Limits, Priority
from fcon_server.budgets.tasks import budget_waits
from fcon_server.budgets.waits import hand_on, park, wake, wake_due
from fcon_server.budgets.windows import read_limits
from fcon_server.engine.claims import ClaimedTask, claim
from fcon_server.engine.errors import LeaseLostError
from fcon_server.engine.operators import cancel_task
from fcon_server.engine.runs import NewRun, add_run, cancel_run
from fcon_server.engine.settings import default_settings
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.engine.waits import wake as wake_task
from fcon_server.engine.waits import wake_budget_waiters
from fcon_server.store.context import Context
from fcon_server.store.errors import StoreError
from fcon_server.store.ids import new_id
from fcon_server.store.tables import BUDGET
from fcon_server.store.transaction import Store, Transaction

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

SETTINGS = default_settings()
LATER = datetime(2099, 1, 1, tzinfo=UTC)  # after the full window ends: a park waits only until that end
SOONER = datetime(2026, 1, 1, tzinfo=UTC)  # before it ends, so a park waits until then (a time passed already)


@dataclass(frozen=True)
class TaskRow:
    state: str
    tries_spent: int
    claim_count: int
    not_before: datetime
    waiting_reason: str | None
    waits_for_budget: str | None
    row_version: int


TASK_ROW = """
    SELECT state, tries_spent, claim_count, not_before, waiting_reason, waits_for_budget, row_version
    FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""


def claimed_task(store: Store, tenant: Context, flow_id: UUID) -> ClaimedTask:
    """Adds a deliver task of the flow and claims it."""
    with store.transaction(tenant) as tx:
        add_task(tx, NewTask(kind="deliver", flow_id=flow_id, package_version="1.0.0", delivery_id=a_delivery(tx)))
    with store.transaction(tenant) as tx:
        claimed = claim(tx, SETTINGS)
    assert claimed is not None
    return claimed


def filled(store: Store, tenant: Context, budget: str = "shop-api") -> Granted | MustWait | NeverFits:
    """Fills the tenant's `budget`: one call a day, taken (a wait once it is taken already); gives the take's answer."""
    with store.transaction(tenant) as tx:
        if read_limits(tx, budget) == Limits():
            tx.insert(BUDGET, {"name": budget, "per_day": 1})
    return take(store, tenant.tenant_id, budget, "high", want=1, cost=1)


def parked(store: Store, tenant: Context, flow_id: UUID, budget: str = "shop-api", until: datetime = LATER) -> UUID:
    """A claimed task of the flow, parked waiting for `budget`, which is full, until `until`; gives its id."""
    filled(store, tenant, budget)
    claimed = claimed_task(store, tenant, flow_id)
    with store.transaction(tenant) as tx:
        park(tx, claimed, budget, until)
    return claimed.id


@dataclass(frozen=True)
class RunVersion:
    row_version: int


def run_version(store: Store, tenant: Context, run_id: UUID) -> int:
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(
            RunVersion,
            "SELECT row_version FROM fcon.run WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": run_id},
        )
    assert row is not None
    return row.row_version


def read(store: Store, tenant: Context, task_id: UUID) -> TaskRow:
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(TaskRow, TASK_ROW, {"id": task_id})
    assert row is not None
    return row


# -- parking --------------------------------------------------------------------


def test_a_parked_task_waits_for_its_budget(store: Store, tenant: Context, flow_id: UUID):
    task_id = parked(store, tenant, flow_id)

    row = read(store, tenant, task_id)
    assert (row.state, row.waiting_reason, row.waits_for_budget) == ("waiting", "budget", "shop-api")


def test_a_parked_task_waits_until_the_window_frees(store: Store, tenant: Context, flow_id: UUID):
    task_id = parked(store, tenant, flow_id, until=SOONER)

    assert read(store, tenant, task_id).not_before == SOONER


def test_a_parked_task_spends_no_try(store: Store, tenant: Context, flow_id: UUID):
    task_id = parked(store, tenant, flow_id)

    row = read(store, tenant, task_id)
    assert (row.tries_spent, row.claim_count) == (0, 0)


def parked_again(
    store: Store, tenant: Context, *, progressed: bool, until: datetime = LATER + timedelta(days=1)
) -> None:
    """Wakes the waiting task, claims it again and parks it again until `until`, having `progressed` or not since the claim."""
    with store.transaction(tenant) as tx:
        wake(tx, "shop-api")
    with store.transaction(tenant) as tx:
        claimed = claim(tx, SETTINGS)
    assert claimed is not None
    with store.transaction(tenant) as tx:
        park(tx, claimed, "shop-api", until, progressed=progressed)


def waits_of(store: Store, tenant: Context, task_id: UUID) -> int:
    with store.transaction(tenant) as tx:
        return budget_waits(tx, task_id).budget_waits_without_progress


def test_each_park_without_progress_counts_one_more_wait_across_claims(store: Store, tenant: Context, flow_id: UUID):
    """Convention 19 (adversarial round 2): the count outlives the claim, so the supervisor can stop a task that never gets on."""
    task_id = parked(store, tenant, flow_id, until=SOONER)
    parked_again(store, tenant, progressed=False, until=SOONER + timedelta(hours=1))

    assert waits_of(store, tenant, task_id) == 2


def test_a_park_for_the_same_window_again_is_not_counted_again(store: Store, tenant: Context, flow_id: UUID):
    """Adversarial round 3, L2-7: calls given back that leave too little room wake it; that wait is the same one."""
    task_id = parked(store, tenant, flow_id)
    parked_again(store, tenant, progressed=False, until=LATER)

    assert waits_of(store, tenant, task_id) == 1


def test_a_park_keeps_the_cursors_its_claim_was_at(store: Store, tenant: Context, flow_id: UUID):
    """The owner, 23-Dec-2026 (R5-1): the next claims know them, so a cursor going back to one is no progress."""
    task_id = parked(store, tenant, flow_id)
    with store.transaction(tenant) as tx:
        wake(tx, "shop-api")
    with store.transaction(tenant) as tx:
        claimed = claim(tx, SETTINGS)
    assert claimed is not None
    with store.transaction(tenant) as tx:
        park(tx, claimed, "shop-api", LATER, cursors=("a1", "b2"))

    with store.transaction(tenant) as tx:
        assert set(budget_waits(tx, task_id).budget_cursors_seen) == {"a1", "b2"}


def test_a_park_after_progress_counts_its_waits_from_none_again(store: Store, tenant: Context, flow_id: UUID):
    task_id = parked(store, tenant, flow_id)
    parked_again(store, tenant, progressed=True)

    assert waits_of(store, tenant, task_id) == 0


def test_a_park_waits_no_longer_than_the_window_full_now(store: Store, tenant: Context, flow_id: UUID):
    """Adversarial round 5, L2-6: a limit changed since the take may leave a sooner window full, not the one it named."""
    task_id = parked(store, tenant, flow_id)  # the take named 2099; the day's one call is used, so the day is full

    tomorrow = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    assert read(store, tenant, task_id).not_before == tomorrow


def test_a_task_whose_claim_was_lost_is_not_parked(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)
    lost = replace(claimed, claim_token=new_id())

    with pytest.raises(LeaseLostError), store.transaction(tenant) as tx:
        park(tx, lost, "shop-api", LATER)


def test_a_park_whose_budget_has_room_by_now_queues_the_task_at_once(store: Store, tenant: Context, flow_id: UUID):
    answer = filled(store, tenant)
    assert isinstance(answer, Granted)
    waited = filled(store, tenant)
    assert isinstance(waited, MustWait)
    give_back(store, tenant.tenant_id, answer.block, unused=1)  # before the park: it wakes nobody
    claimed = claimed_task(store, tenant, flow_id)

    with store.transaction(tenant) as tx:
        park(tx, claimed, "shop-api", waited.until, calls=waited.calls, priority=waited.priority)

    row = read(store, tenant, claimed.id)
    assert (row.state, row.waits_for_budget, row.not_before <= datetime.now(UTC)) == ("queued", None, True)


@pytest.mark.parametrize(("priority", "state"), [("normal", "waiting"), ("high", "queued")])
def test_a_park_looks_for_room_for_its_block_at_its_priority(
    store: Store, tenant: Context, flow_id: UUID, priority: Priority, state: str
):
    limit(store, tenant, per_day=10, reserved_percent=30)  # 7 a day at normal priority
    for _ in range(8):
        take(store, tenant.tenant_id, "shop-api", "high", want=1, cost=1)
    claimed = claimed_task(store, tenant, flow_id)

    with store.transaction(tenant) as tx:
        park(tx, claimed, "shop-api", LATER, calls=1, priority=priority)

    assert read(store, tenant, claimed.id).state == state


def claimed_read(store: Store, tenant: Context, flow_id: UUID) -> ClaimedTask:
    """Adds a run of the flow with a read task, and claims the read."""
    with store.transaction(tenant) as tx:
        run_id = add_run(tx, NewRun(flow_id, "hand", start_key=f"read-{new_id()}"))
        assert run_id is not None
        add_task(tx, NewTask(kind="read", flow_id=flow_id, package_version="1.0.0", run_id=run_id))
    with store.transaction(tenant) as tx:
        claimed = claim(tx, SETTINGS)
    assert claimed is not None
    return claimed


def ask_to_cancel(store: Store, tenant: Context, task_id: UUID) -> None:
    """An operator asks the claimed task to cancel: its worker sees the flag."""
    with store.transaction(tenant) as tx:
        cancel_task(tx, task_id, read(store, tenant, task_id).row_version)


def test_a_read_asked_to_cancel_ends_cancelled_instead_of_waiting(store: Store, tenant: Context, flow_id: UUID):
    filled(store, tenant)
    claimed = claimed_read(store, tenant, flow_id)
    ask_to_cancel(store, tenant, claimed.id)

    with store.transaction(tenant) as tx:
        ended = park(tx, claimed, "shop-api", LATER)

    row = read(store, tenant, claimed.id)
    assert (ended, row.state, row.waits_for_budget) == ("cancelled", "cancelled", None)


def test_a_read_whose_claim_was_lost_is_neither_parked_nor_cancelled(store: Store, tenant: Context, flow_id: UUID):
    filled(store, tenant)
    lost = replace(claimed_read(store, tenant, flow_id), claim_token=new_id())

    with pytest.raises(LeaseLostError), store.transaction(tenant) as tx:
        park(tx, lost, "shop-api", LATER)

    assert read(store, tenant, lost.id).state == "claimed"


def test_a_deliver_task_asked_to_cancel_still_waits_as_its_worker_never_reads_the_flag(
    store: Store, tenant: Context, flow_id: UUID
):
    filled(store, tenant)
    claimed = claimed_task(store, tenant, flow_id)
    ask_to_cancel(store, tenant, claimed.id)

    with store.transaction(tenant) as tx:
        ended = park(tx, claimed, "shop-api", LATER)

    assert (ended, read(store, tenant, claimed.id).state) == ("waiting", "waiting")


# -- waking ---------------------------------------------------------------------


def test_a_wake_queues_every_waiter_of_the_budget(store: Store, tenant: Context, flow_id: UUID):
    waiters = [parked(store, tenant, flow_id) for _ in range(2)]

    with store.transaction(tenant) as tx:
        woken = wake(tx, "shop-api")

    assert (woken, [read(store, tenant, each).state for each in waiters]) == (2, ["queued", "queued"])


def test_a_woken_task_waits_for_no_budget(store: Store, tenant: Context, flow_id: UUID):
    task_id = parked(store, tenant, flow_id)

    with store.transaction(tenant) as tx:
        wake(tx, "shop-api")

    row = read(store, tenant, task_id)
    assert (row.waiting_reason, row.waits_for_budget) == (None, None)


def test_a_woken_task_may_be_claimed_at_once(store: Store, tenant: Context, flow_id: UUID):
    task_id = parked(store, tenant, flow_id)

    with store.transaction(tenant) as tx:
        wake(tx, "shop-api")

    assert read(store, tenant, task_id).not_before <= datetime.now(UTC)


def test_a_wake_leaves_another_budgets_waiters(store: Store, tenant: Context, flow_id: UUID):
    task_id = parked(store, tenant, flow_id, budget="mail-api")

    with store.transaction(tenant) as tx:
        wake(tx, "shop-api")

    assert read(store, tenant, task_id).state == "waiting"


def test_a_wake_leaves_another_tenants_waiters(
    store: Store, tenant: Context, flow_id: UUID, new_tenant: Callable[[], Context], new_flow: Callable[..., UUID]
):
    other = new_tenant()
    task_id = parked(store, other, new_flow(other))

    with store.transaction(tenant) as tx:
        wake(tx, "shop-api")

    assert read(store, other, task_id).state == "waiting"


def test_calls_given_back_wake_the_budgets_waiters(store: Store, tenant: Context, flow_id: UUID):
    answer = filled(store, tenant)
    assert isinstance(answer, Granted)
    task_id = parked(store, tenant, flow_id)

    give_back(store, tenant.tenant_id, answer.block, unused=1)

    assert read(store, tenant, task_id).state == "queued"


def limit(store: Store, tenant: Context, **values: object) -> None:
    """Sets the tenant's limits of shop-api, straight through the store."""
    with store.transaction(tenant) as tx:
        tx.insert(BUDGET, {"name": "shop-api", **values})


def test_calls_given_back_that_leave_no_room_at_normal_priority_wake_nobody(
    store: Store, tenant: Context, flow_id: UUID
):
    limit(store, tenant, per_day=10, reserved_percent=30)  # 7 a day at normal priority
    blocks = [take(store, tenant.tenant_id, "shop-api", "high", want=1, cost=1) for _ in range(10)]
    task_id = parked(store, tenant, flow_id)
    last = blocks[-1]
    assert isinstance(last, Granted)

    give_back(store, tenant.tenant_id, last.block, unused=1)  # 9 used

    assert read(store, tenant, task_id).state == "waiting"


def test_a_block_all_used_wakes_nobody(store: Store, tenant: Context, flow_id: UUID):
    answer = filled(store, tenant)
    assert isinstance(answer, Granted)
    task_id = parked(store, tenant, flow_id)

    give_back(store, tenant.tenant_id, answer.block, unused=0)

    assert read(store, tenant, task_id).state == "waiting"


def test_the_tick_wakes_the_waiters_whose_window_has_ended(store: Store, tenant: Context, flow_id: UUID):
    task_id = parked(store, tenant, flow_id, until=datetime.now(UTC) - timedelta(seconds=1))

    woken = wake_due(store)

    assert (woken >= 1, read(store, tenant, task_id).state) == (True, "queued")


def test_the_tick_leaves_the_waiters_whose_window_has_not_ended(store: Store, tenant: Context, flow_id: UUID):
    task_id = parked(store, tenant, flow_id, until=LATER)

    wake_due(store)

    assert read(store, tenant, task_id).state == "waiting"


def test_the_tick_wakes_every_tenants_due_waiters(
    store: Store, tenant: Context, flow_id: UUID, new_tenant: Callable[[], Context], new_flow: Callable[..., UUID]
):
    other = new_tenant()
    due = datetime.now(UTC) - timedelta(seconds=1)
    waiters = [
        (tenant, parked(store, tenant, flow_id, until=due)),
        (other, parked(store, other, new_flow(other), until=due)),
    ]

    wake_due(store)

    assert [read(store, owner, task_id).state for owner, task_id in waiters] == ["queued", "queued"]


def test_the_tick_wakes_the_other_budgets_when_one_fails_and_logs_it(
    store: Store,
    tenant: Context,
    flow_id: UUID,
    new_tenant: Callable[[], Context],
    new_flow: Callable[..., UUID],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    other = new_tenant()
    due = datetime.now(UTC) - timedelta(seconds=1)
    task_id = parked(store, tenant, flow_id, until=due)
    parked(store, other, new_flow(other), until=due)
    waking = wake_budget_waiters

    def failing_for_the_other(tx: Transaction, budget: str, **kwargs: Any) -> int:
        if tx.tenant_id == other.tenant_id:
            raise StoreError("the database could not do this")
        return waking(tx, budget, **kwargs)

    monkeypatch.setattr("fcon_server.budgets.waits.wake_budget_waiters", failing_for_the_other)

    with caplog.at_level(logging.WARNING, logger="fcon.budgets"):
        wake_due(store)

    assert read(store, tenant, task_id).state == "queued"
    assert (
        f"tenant {other.tenant_id}: budget shop-api: waiting tasks not woken, tried again next time:"
        " StoreError: the database could not do this"
    ) in caplog.text


# -- other ways out of the wait --------------------------------------------------


def test_an_operators_cancel_clears_the_budget_waited_for(store: Store, tenant: Context, flow_id: UUID):
    task_id = parked(store, tenant, flow_id)

    with store.transaction(tenant) as tx:
        cancel_task(tx, task_id, read(store, tenant, task_id).row_version)

    row = read(store, tenant, task_id)
    assert (row.state, row.waits_for_budget) == ("cancelled", None)


def test_a_cancelled_run_clears_its_tasks_budget_waits(store: Store, tenant: Context, flow_id: UUID):
    with store.transaction(tenant) as tx:
        run_id = add_run(tx, NewRun(flow_id, "hand", start_key="budget-wait"))
        assert run_id is not None
        add_task(tx, NewTask(kind="read", flow_id=flow_id, package_version="1.0.0", run_id=run_id))
    with store.transaction(tenant) as tx:
        claimed = claim(tx, SETTINGS)
    assert claimed is not None
    filled(store, tenant)
    with store.transaction(tenant) as tx:
        park(tx, claimed, "shop-api", LATER)
    with store.transaction(tenant) as tx:
        cancel_run(tx, run_id, run_version(store, tenant, run_id))

    assert read(store, tenant, claimed.id).waits_for_budget is None


def test_the_engines_wake_of_a_task_clears_the_budget_waited_for(store: Store, tenant: Context, flow_id: UUID):
    task_id = parked(store, tenant, flow_id)

    with store.transaction(tenant) as tx:
        wake_task(tx, task_id)

    assert read(store, tenant, task_id).waits_for_budget is None


# -- logs -------------------------------------------------------------------------


def test_a_park_is_logged_with_its_budget_full_window_and_end(
    store: Store, tenant: Context, flow_id: UUID, caplog: pytest.LogCaptureFixture
):
    filled(store, tenant)
    claimed = claimed_task(store, tenant, flow_id)

    with caplog.at_level(logging.INFO, logger="fcon.budgets"), store.transaction(tenant) as tx:
        park(tx, claimed, "shop-api", SOONER, window="day")

    assert (
        f"tenant {tenant.tenant_id}: deliver task {claimed.id}: waiting for budget shop-api,"
        f" its day window full, until 2026-01-01 00:00:00 UTC"
    ) in caplog.text


def test_a_wake_is_logged_with_how_many_it_woke(
    store: Store, tenant: Context, flow_id: UUID, caplog: pytest.LogCaptureFixture
):
    for _ in range(2):
        parked(store, tenant, flow_id)

    with caplog.at_level(logging.INFO, logger="fcon.budgets"), store.transaction(tenant) as tx:
        wake(tx, "shop-api")

    assert f"tenant {tenant.tenant_id}: budget shop-api: 2 waiting tasks woken" in caplog.text


def test_a_cancel_committed_while_the_park_looks_is_not_lost(
    store: Store, tenant: Context, flow_id: UUID, database_url: str
):
    """Adversarial round 1, L1-6: the park reads the cancel flag with the task's row locked, so a cancel it waited for counts."""
    filled(store, tenant)
    claimed = claimed_read(store, tenant, flow_id)
    ended: list[str] = []
    with psycopg.connect(database_url) as operator:  # an operator's cancel, not committed yet
        operator.execute(
            "UPDATE fcon.task SET is_cancel_requested = true WHERE tenant_id = %s AND id = %s",
            [tenant.tenant_id, claimed.id],
        )

        def parks() -> None:
            with store.transaction(tenant) as tx:
                ended.append(park(tx, claimed, "shop-api", LATER))

        parker = threading.Thread(target=parks)
        parker.start()
        for _ in range(100):  # until the park waits for the task's row
            row = operator.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
            ).fetchone()
            if row is not None and int(str(row[0])) > 0:
                break
            threading.Event().wait(0.05)
        operator.commit()
    parker.join()

    assert ended == ["cancelled"]


def test_a_wait_handed_on_while_the_budget_has_room_queues_the_task_at_once(
    store: Store, tenant: Context, flow_id: UUID
):
    """Calls given back since the take: the task taking over the wait would else wait for nothing."""
    ran = claimed_task(store, tenant, flow_id)
    with store.transaction(tenant) as tx:
        add_task(tx, NewTask(kind="deliver", flow_id=flow_id, package_version="1.0.0", delivery_id=a_delivery(tx)))
    with store.transaction(tenant) as tx:
        next_id = claim(tx, SETTINGS)
    assert next_id is not None
    with store.transaction(tenant) as tx:  # back to queued, as a slice's next seal would be
        tx.execute(
            "UPDATE fcon.task SET state = 'queued', claim_token = NULL WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": next_id.id},
        )

    with store.transaction(tenant) as tx:
        hand_on(tx, ran, next_id.id, MustWait("shop-api", LATER))

    row = read(store, tenant, next_id.id)
    assert (row.state, row.waits_for_budget) == ("queued", None)
