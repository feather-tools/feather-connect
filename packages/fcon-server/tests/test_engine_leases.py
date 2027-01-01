"""Renewing a claim's lease, and the token that fences every write of a claim (engine-core tasks 3.1 to 3.3).

A renewal moves the lease's end by the database's clock and reports a cancel asked for; a stale
token raises and changes nothing. A zombie's `finish` raises, so its effect rolls back. Every
test starts with no other tenant's task queued.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from uuid import UUID

import pytest
from server_kit import a_delivery

from fcon_server.engine.attempts import finish
from fcon_server.engine.claims import ClaimedTask, claim
from fcon_server.engine.errors import LeaseLostError
from fcon_server.engine.leases import renew, time_left
from fcon_server.engine.operators import cancel_task
from fcon_server.engine.settings import default_settings
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

type ForceTask = Callable[..., None]  # the `force_task` fixture

SETTINGS = default_settings()
LONGER = replace(SETTINGS, lease=timedelta(hours=1))


@dataclass(frozen=True)
class Lease:
    lease_ends_at: datetime
    row_version: int
    at: datetime


LEASE = """
    SELECT lease_ends_at, row_version, statement_timestamp() AS at
    FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""


def claimed_task(store: Store, tenant: Context, flow_id: UUID) -> ClaimedTask:
    with store.transaction(tenant) as tx:
        add_task(tx, deliver_task(flow_id, a_delivery(tx)))
    with store.transaction(tenant) as tx:
        claimed = claim(tx, SETTINGS)
    assert claimed is not None
    return claimed


def lease(store: Store, tenant: Context, task_id: UUID) -> Lease:
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(Lease, LEASE, {"id": task_id})
    assert row is not None
    return row


def test_a_renewal_with_the_current_token_moves_the_leases_end(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)
    before = lease(store, tenant, claimed.id).at

    with store.transaction(tenant) as tx:
        renew(tx, claimed, LONGER)

    assert lease(store, tenant, claimed.id).lease_ends_at >= before + LONGER.lease


def test_a_renewal_with_a_stale_token_raises(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)

    with pytest.raises(LeaseLostError), store.transaction(tenant) as tx:
        renew(tx, replace(claimed, claim_token=new_id()), LONGER)


def test_a_renewal_with_a_stale_token_changes_nothing(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)
    was = lease(store, tenant, claimed.id)

    with pytest.raises(LeaseLostError), store.transaction(tenant) as tx:
        renew(tx, replace(claimed, claim_token=new_id()), LONGER)

    now = lease(store, tenant, claimed.id)
    assert (now.lease_ends_at, now.row_version) == (was.lease_ends_at, was.row_version)


def test_a_renewal_in_another_tenants_context_raises(
    store: Store, new_tenant: Callable[[], Context], new_flow: Callable[[Context], UUID]
):
    """The claim gives the task's tenant; every later statement runs in a context built from it (decision 2)."""
    owner, other = new_tenant(), new_tenant()
    claimed = claimed_task(store, owner, new_flow(owner))

    with pytest.raises(LeaseLostError), store.transaction(other) as tx:
        renew(tx, claimed, LONGER)


def test_a_renewal_reports_a_cancel_asked_for(store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask):
    claimed = claimed_task(store, tenant, flow_id)
    force_task(tenant, claimed.id, is_cancel_requested=True)

    with store.transaction(tenant) as tx:
        cancel_asked = renew(tx, claimed, SETTINGS)

    assert cancel_asked is True


def test_a_renewal_without_a_cancel_asked_for_reports_none(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)

    with store.transaction(tenant) as tx:
        cancel_asked = renew(tx, claimed, SETTINGS)

    assert cancel_asked is False


@dataclass(frozen=True)
class Flag:
    is_cancel_requested: bool


FLAG = "SELECT is_cancel_requested FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


def test_an_operators_cancel_at_the_version_read_before_a_renewal_applies(store: Store, tenant: Context, flow_id: UUID):
    """A renewal is no edit a person makes, so it doesn't refuse the operator's cancel as changed by someone else."""
    claimed = claimed_task(store, tenant, flow_id)
    read_by_the_operator = lease(store, tenant, claimed.id).row_version
    with store.transaction(tenant) as tx:
        renew(tx, claimed, SETTINGS)

    with store.transaction(tenant) as tx:
        cancel_task(tx, claimed.id, read_by_the_operator)
        flag = tx.fetch_one(Flag, FLAG, {"id": claimed.id})

    assert flag == Flag(is_cancel_requested=True)


@dataclass(frozen=True)
class State:
    state: str


STATE = "SELECT state FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


def state(store: Store, tenant: Context, task_id: UUID) -> str | None:
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(State, STATE, {"id": task_id})
    return None if row is None else row.state


def deliver_task(flow_id: UUID, delivery_id: UUID) -> NewTask:
    return NewTask(kind="deliver", flow_id=flow_id, package_version="1.0.0", delivery_id=delivery_id)


def test_a_finish_with_the_current_token_marks_the_task_done(store: Store, tenant: Context, flow_id: UUID):
    claimed = claimed_task(store, tenant, flow_id)

    with store.transaction(tenant) as tx:
        finish(tx, claimed)

    assert state(store, tenant, claimed.id) == "done"


def test_a_zombies_finish_after_its_task_was_claimed_again_rolls_its_effect_back(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask
):
    """The zombie's transaction stays open while, on other connections, the task is reclaimed and claimed again."""
    zombie = claimed_task(store, tenant, flow_id)
    effect: UUID | None = None

    with pytest.raises(LeaseLostError), store.transaction(tenant) as late:
        effect = add_task(late, deliver_task(flow_id, a_delivery(late)))
        force_task(tenant, zombie.id, state="queued")  # the sweeper's reclaim (task 8.1)
        with store.transaction(tenant) as other:
            assert claim(other, SETTINGS) is not None
        finish(late, zombie)

    assert effect is not None and state(store, tenant, effect) is None


def test_a_claims_time_left_is_told_by_the_database_and_none_once_it_is_someone_elses(
    store: Store, tenant: Context, flow_id: UUID
):
    claimed = claimed_task(store, tenant, flow_id)

    with store.transaction(tenant) as tx:
        left = time_left(tx, claimed)
        stale = time_left(tx, replace(claimed, claim_token=new_id()))

    assert 0 < left <= SETTINGS.lease.total_seconds()
    assert stale == 0
