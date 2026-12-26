"""What a claim takes first of one flow's waiting work (urgent-work-first; ADR 0056).

By trigger, then age: by hand, an event, the scheduled poll, the full comparison. One of the flow's
places is kept for the first two, and a trigger none of whose tasks was claimed for a minute gets
its turn. Between flows, and by priority, nothing changes. Every test starts with no other tenant's
task queued (`empty_queue`); "a minute ago" is written on the row, never waited for.
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from server_kit import a_delivery

from fcon_server.engine.claims import claim
from fcon_server.engine.settings import default_settings
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.engine.triggers import Trigger
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

type ForceTask = Callable[..., None]  # the `force_task` fixture

SETTINGS = default_settings()
TRIGGERS: tuple[Trigger, ...] = ("comparison", "poll", "event", "manual")  # the last goes first


def ago(**length: float) -> datetime:
    return datetime.now(UTC) - timedelta(**length)


class Flow:
    """A flow's waiting deliver tasks, added by their trigger, and claimed one by one."""

    def __init__(self, store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask) -> None:
        self.store, self.tenant, self.id, self.force_task = store, tenant, flow_id, force_task

    def waits(self, trigger: Trigger, *, waited: timedelta | None = None, **values: object) -> UUID:
        """Adds a task of the trigger, waiting since `waited` ago when given."""
        with self.store.transaction(self.tenant) as tx:
            task = NewTask("deliver", self.id, "1.0.0", delivery_id=a_delivery(tx), trigger=trigger)
            task_id = add_task(tx, replace(task, **values))
        assert task_id is not None
        if waited is not None:
            self.force_task(self.tenant, task_id, not_before=datetime.now(UTC) - waited)
        return task_id

    def claims(self, *, cap: int = SETTINGS.cap_per_flow, only_urgent: bool = False) -> str | None:
        """Claims the next task of any flow; gives its trigger, or None when there is none to claim."""
        with self.store.transaction(self.tenant) as tx:
            claimed = claim(tx, replace(SETTINGS, cap_per_flow=cap), only_urgent=only_urgent)
        return None if claimed is None else claimed.trigger


@pytest.fixture
def flow(store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask) -> Flow:
    return Flow(store, tenant, flow_id, force_task)


# -- the order --------------------------------------------------------------------


def test_waiting_work_is_claimed_by_what_started_it(flow: Flow):
    for trigger in TRIGGERS:
        flow.waits(trigger)

    assert [flow.claims() for _ in TRIGGERS] == ["manual", "event", "poll", "comparison"]


def test_work_started_the_same_way_is_claimed_oldest_first(flow: Flow, store: Store, tenant: Context):
    first, second = flow.waits("event"), flow.waits("event")

    with store.transaction(tenant) as tx:
        claimed = [claim(tx, SETTINGS), claim(tx, SETTINGS)]

    assert [each.id for each in claimed if each is not None] == [first, second]


def test_another_flows_first_task_still_goes_before_a_flows_second_event(
    flow: Flow, store: Store, tenant: Context, new_flow: Callable[[Context], UUID], force_task: ForceTask
):
    flow.waits("event")
    flow.waits("event")
    Flow(store, tenant, new_flow(tenant), force_task).waits("comparison")

    assert [flow.claims() for _ in range(3)] == ["event", "comparison", "event"]


def test_a_high_priority_task_still_goes_before_an_urgent_one(flow: Flow):
    flow.waits("manual")
    flow.waits("poll", priority="high")

    assert flow.claims() == "poll"


# -- the kept place ---------------------------------------------------------------


def test_scheduled_work_leaves_a_flows_last_place_free(flow: Flow):
    for _ in range(3):
        flow.waits("comparison")

    assert [flow.claims(cap=3) for _ in range(3)] == ["comparison", "comparison", None]


def test_an_event_takes_the_place_a_long_comparison_left_free(flow: Flow):
    for _ in range(4):
        flow.waits("comparison", waited=timedelta(hours=1))
    assert [flow.claims(cap=3) for _ in range(3)] == ["comparison", "comparison", None]

    flow.waits("event")

    assert flow.claims(cap=3) == "event"


def test_urgent_work_may_take_every_place_of_a_flow(flow: Flow):
    for _ in range(4):
        flow.waits("event")

    assert [flow.claims(cap=3) for _ in range(4)] == ["event", "event", "event", None]


def test_a_flow_with_one_place_keeps_none(flow: Flow):
    flow.waits("poll")

    assert flow.claims(cap=1) == "poll"


def test_a_claim_for_urgent_work_alone_leaves_scheduled_work_waiting(flow: Flow):
    flow.waits("poll", waited=timedelta(hours=1))
    flow.waits("event")

    assert [flow.claims(only_urgent=True) for _ in range(2)] == ["event", None]


# -- the turns --------------------------------------------------------------------


def test_a_poll_that_waited_a_minute_gets_a_turn_ahead_of_urgent_work(flow: Flow):
    flow.waits("poll", waited=timedelta(minutes=2))
    flow.waits("manual")

    assert [flow.claims(), flow.claims()] == ["poll", "manual"]


def test_a_steady_stream_of_events_does_not_starve_a_poll_nor_a_comparison(flow: Flow):
    """One place, so each claim is a choice: each task ends as it is claimed, and new events always wait."""
    flow.waits("comparison", waited=timedelta(minutes=2))
    flow.waits("poll", waited=timedelta(minutes=2))

    claimed: list[str | None] = []
    for _ in range(4):
        flow.waits("event")
        claimed.append(flow.claims())

    assert claimed == ["poll", "comparison", "event", "event"]


def test_one_task_a_minute_gets_a_turn_however_many_wait(flow: Flow):
    for _ in range(3):
        flow.waits("comparison", waited=timedelta(hours=1))
        flow.waits("event")

    assert [flow.claims() for _ in range(4)] == ["comparison", "event", "event", "event"]


def test_a_trigger_gets_another_turn_a_minute_after_its_last_claim(flow: Flow, tenant: Context, force_task: ForceTask):
    claimed_before = flow.waits("poll")
    flow.claims()
    force_task(tenant, claimed_before, last_claimed_at=ago(seconds=61))
    flow.waits("poll", waited=timedelta(minutes=2))
    flow.waits("event")

    assert flow.claims() == "poll"


def test_of_two_overdue_turns_the_trigger_served_longest_ago_goes_first(
    flow: Flow, tenant: Context, force_task: ForceTask
):
    """Tasks longer than a minute leave both turns overdue at every claim: the tie must not always go to the event."""
    served = flow.waits("event")
    flow.claims()
    force_task(tenant, served, last_claimed_at=ago(seconds=61))
    flow.waits("event", waited=timedelta(minutes=2))
    flow.waits("comparison", waited=timedelta(minutes=5))

    assert flow.claims() == "comparison"


def test_work_started_by_hand_still_goes_first_when_a_long_comparisons_turn_is_due(
    flow: Flow, tenant: Context, force_task: ForceTask
):
    """Comparisons longer than a minute leave their turn due at every claim: it must not shut out the operator's sync."""
    served = flow.waits("comparison")
    flow.claims()
    force_task(tenant, served, last_claimed_at=ago(seconds=61))
    flow.waits("comparison", waited=timedelta(minutes=5))
    flow.waits("manual", waited=timedelta(minutes=2))

    assert flow.claims() == "manual"


def test_a_turn_goes_to_the_task_that_waited_longest(flow: Flow, store: Store, tenant: Context):
    flow.waits("poll", waited=timedelta(minutes=2))
    longest = flow.waits("poll", waited=timedelta(minutes=9))
    flow.waits("event")

    with store.transaction(tenant) as tx:
        claimed = claim(tx, SETTINGS)

    assert claimed is not None and claimed.id == longest
