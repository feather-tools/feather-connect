"""Claiming a task (engine-core tasks 2.2 to 2.6, design decisions 2, 6 and 7).

A claim takes one queued task whose "not before" has passed, across tenants, fairly between
flows, and gives it a new claim token and a lease that ends by the database's clock. Every test
starts with no other tenant's task queued (`empty_queue`).
"""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import psycopg
import pytest
from server_kit import a_delivery

from fcon_server.engine.claims import ClaimedTask, claim
from fcon_server.engine.settings import Settings, default_settings
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.store.clock import FixedClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import ConnectionSource, Store

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

type ForceTask = Callable[..., None]  # the `force_task` fixture

SETTINGS = default_settings()


@dataclass(frozen=True)
class TaskRow:
    state: str
    claim_token: UUID | None
    claim_count: int
    lease_ends_at: datetime | None
    updated_at: datetime
    updated_by: str
    row_version: int


TASK_ROW = """
    SELECT state, claim_token, claim_count, lease_ends_at, updated_at, updated_by, row_version
    FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""


@dataclass(frozen=True)
class DatabaseTime:
    at: datetime


def add(store: Store, tenant: Context, flow_id: UUID, **values: object) -> UUID:
    """Adds a deliver task of the flow `flow_id`, changed by `values`, and gives its id."""
    with store.transaction(tenant) as tx:
        delivery_id = a_delivery(tx)
        task = replace(
            NewTask(kind="deliver", flow_id=flow_id, package_version="1.0.0", delivery_id=delivery_id), **values
        )
        task_id = add_task(tx, task)
    assert task_id is not None
    return task_id


def claim_one(store: Store, tenant: Context, settings: Settings = SETTINGS) -> ClaimedTask | None:
    with store.transaction(tenant) as tx:
        return claim(tx, settings)


def read(store: Store, tenant: Context, task_id: UUID) -> TaskRow:
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(TaskRow, TASK_ROW, {"id": task_id})
    assert row is not None
    return row


def database_time(store: Store, tenant: Context) -> datetime:
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(DatabaseTime, "SELECT statement_timestamp() AS at")
    assert row is not None
    return row.at


def test_a_claim_takes_a_queued_task_whose_not_before_has_passed(store: Store, tenant: Context, flow_id: UUID):
    task_id = add(store, tenant, flow_id)

    claimed = claim_one(store, tenant)

    assert claimed is not None and claimed.id == task_id and read(store, tenant, task_id).state == "claimed"


def test_a_claim_gives_the_task_with_its_tenant(
    store: Store, new_tenant: Callable[[], Context], new_flow: Callable[[Context], UUID]
):
    other, mine = new_tenant(), new_tenant()
    add(store, other, new_flow(other))

    claimed = claim_one(store, mine)

    assert claimed is not None and claimed.tenant_id == other.tenant_id


def test_with_no_task_to_claim_a_claim_gives_none(store: Store, tenant: Context):
    assert claim_one(store, tenant) is None


def test_a_claim_records_its_token_on_the_task(store: Store, tenant: Context, flow_id: UUID):
    task_id = add(store, tenant, flow_id)

    claimed = claim_one(store, tenant)

    assert claimed is not None and read(store, tenant, task_id).claim_token == claimed.claim_token


def test_a_claimed_tasks_repr_never_shows_its_token(store: Store, tenant: Context, flow_id: UUID):
    """So a log line or an error message that prints the claimed task never names the token (design § Threats)."""
    add(store, tenant, flow_id)
    claimed = claim_one(store, tenant)
    assert claimed is not None

    assert str(claimed.claim_token) not in repr(claimed)


def test_each_claim_gets_a_new_token(store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask):
    task_id = add(store, tenant, flow_id)
    first = claim_one(store, tenant)
    force_task(tenant, task_id, state="queued")

    second = claim_one(store, tenant)

    assert first is not None and second is not None and first.claim_token != second.claim_token


def test_each_claim_adds_one_to_the_claim_count(store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask):
    task_id = add(store, tenant, flow_id)
    claim_one(store, tenant)
    force_task(tenant, task_id, state="queued")

    claimed = claim_one(store, tenant)

    assert claimed is not None and claimed.claim_count == read(store, tenant, task_id).claim_count == 2


def test_the_lease_ends_a_lease_after_the_databases_clock(
    store_source: ConnectionSource, tenant: Context, flow_id: UUID
):
    """The store's clock is a year ahead: the lease's end follows the database's, not it."""
    ahead = Store(store_source, FixedClock(datetime.now(UTC) + timedelta(days=365)), new_id)
    task_id = add(ahead, tenant, flow_id)
    before = database_time(ahead, tenant)

    claim_one(ahead, tenant)

    after = database_time(ahead, tenant)
    lease_ends_at = read(ahead, tenant, task_id).lease_ends_at
    assert lease_ends_at is not None and before + SETTINGS.lease <= lease_ends_at <= after + SETTINGS.lease


def test_a_claim_is_an_update_by_the_engine_at_the_stores_time(
    store_source: ConnectionSource, tenant: Context, flow_id: UUID
):
    at = datetime.now(UTC).replace(microsecond=0)
    fixed = Store(store_source, FixedClock(at), new_id)
    task_id = add(fixed, tenant, flow_id)

    claim_one(fixed, tenant)

    row = read(fixed, tenant, task_id)
    assert (row.updated_at, row.updated_by, row.row_version) == (at, "system:engine", 2)


def test_a_task_whose_not_before_lies_ahead_is_not_claimed(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask
):
    task_id = add(store, tenant, flow_id)
    force_task(tenant, task_id, not_before=datetime.now(UTC) + timedelta(hours=1))

    assert claim_one(store, tenant) is None


def test_a_waiting_task_is_not_claimed(store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask):
    task_id = add(store, tenant, flow_id)
    force_task(tenant, task_id, state="waiting", waiting_reason="budget")

    assert claim_one(store, tenant) is None


def test_a_claimed_task_whose_lease_ended_is_not_claimed_again(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask
):
    """Only the sweeper's reclaim (#42 round 3 fix 3) puts it back; the claim never takes over a claimed row."""
    task_id = add(store, tenant, flow_id)
    claim_one(store, tenant)
    force_task(tenant, task_id, lease_ends_at=datetime.now(UTC) - timedelta(hours=1))

    assert claim_one(store, tenant) is None


class _ImpatientConnect:
    """New connections that give up waiting for a lock after two seconds, so a claim that waits fails, not hangs."""

    def __init__(self, url: str) -> None:
        self.url = url

    @contextmanager
    def connection(self) -> Generator[psycopg.Connection[tuple[object, ...]]]:
        with psycopg.connect(self.url, options="-c lock_timeout=2000") as connection:
            yield connection


def test_two_claims_at_once_take_different_tasks(database_url: str, tenant: Context, flow_id: UUID):
    impatient = Store(_ImpatientConnect(database_url), FixedClock(datetime.now(UTC)), new_id)
    add(impatient, tenant, flow_id)
    add(impatient, tenant, flow_id)

    with impatient.transaction(tenant) as first, impatient.transaction(tenant) as second:
        one, other = claim(first, SETTINGS), claim(second, SETTINGS)

    assert one is not None and other is not None and one.id != other.id


def test_claims_take_each_flows_oldest_task_in_turn(
    store: Store, tenant: Context, flow_id: UUID, new_flow: Callable[[Context], UUID]
):
    busy_flow, quiet_flow = new_flow(tenant), new_flow(tenant)
    for _ in range(3):
        add(store, tenant, busy_flow)
    quiet_task = add(store, tenant, quiet_flow)

    first, second = claim_one(store, tenant), claim_one(store, tenant)

    assert first is not None and second is not None
    assert (first.flow_id, second.id) == (busy_flow, quiet_task)


def test_a_flow_at_its_cap_is_skipped(store: Store, tenant: Context, flow_id: UUID):
    add(store, tenant, flow_id)
    add(store, tenant, flow_id)
    capped = replace(SETTINGS, cap_per_flow=1)
    claim_one(store, tenant, capped)

    assert claim_one(store, tenant, capped) is None


def test_a_high_priority_task_is_claimed_first(store: Store, tenant: Context, flow_id: UUID):
    add(store, tenant, flow_id)
    urgent = add(store, tenant, flow_id, priority="high")

    claimed = claim_one(store, tenant)

    assert claimed is not None and claimed.id == urgent


def test_a_waiting_task_holds_no_slot_under_the_cap(
    store: Store, tenant: Context, flow_id: UUID, force_task: ForceTask
):
    waiting = add(store, tenant, flow_id)
    force_task(tenant, waiting, state="waiting", waiting_reason="budget")
    queued = add(store, tenant, flow_id)

    claimed = claim_one(store, tenant, replace(SETTINGS, cap_per_flow=1))

    assert claimed is not None and claimed.id == queued
