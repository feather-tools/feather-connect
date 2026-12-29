"""The run actions of the dashboard's pages (run-actions, design decision 1): Run now and Cancel run.

Run now adds a run started by hand of a flow in the code, with its plan task at the flow's package
version: one per row of a flow over a table of slices, queued behind a run of its flow (and slice)
still going. Cancel cancels a run at the row version the page read. Each needs an operator, and a
reason in a protected environment; each is audited. Every test has a tenant of its own.
"""

import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from fcon_server.api.environment import Environment, NeedsAReasonError
from fcon_server.dashboard.actions import NoSuchFlowError, cancel, run_now
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.store.context import Context
from fcon_server.store.errors import ChangedBySomeoneElseError
from fcon_server.store.tables import CATALOG_DEFINITION
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, NotAllowedError, Role

pytestmark = pytest.mark.database

OPEN = Environment("staging")
PROTECTED = Environment("production", protected=True)
REASON = "the supplier sent new prices"


@dataclass(frozen=True)
class Flow:
    id: UUID
    name: str
    version: str


@dataclass(frozen=True)
class Run:
    id: UUID
    started_by: str
    state: str
    slice: dict[str, str] | None
    row_version: int


@dataclass(frozen=True)
class Plan:
    run_id: UUID
    state: str
    waiting_reason: str | None
    package_version: str


@dataclass(frozen=True)
class Audit:
    table_name: str
    action: str
    created_by: str
    reason: str | None


_FLOW = """
    SELECT e.id, e.name, v.version FROM fcon.catalog_entry e
    JOIN fcon.package_version v ON v.tenant_id = %(tenant_id)s AND v.id = e.package_version_id
    WHERE e.tenant_id = %(tenant_id)s AND e.id = %(id)s
"""
_RUNS = """
    SELECT id, started_by, state, slice, row_version FROM fcon.run
    WHERE tenant_id = %(tenant_id)s ORDER BY created_at, id
"""
_PLANS = """
    SELECT run_id, state, waiting_reason, package_version FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND kind = 'plan' ORDER BY created_at, id
"""
_AUDITS = """
    SELECT table_name, action, created_by, reason FROM fcon.audit
    WHERE tenant_id = %(tenant_id)s AND table_name = 'fcon.run' ORDER BY created_at, id
"""


@pytest.fixture
def flow(store: Store, tenant: Context, new_flow: Callable[[Context], UUID]) -> Flow:
    flow_id = new_flow(tenant)
    with store.transaction(tenant) as tx:
        found = tx.fetch_one(Flow, _FLOW, {"id": flow_id})
    assert found is not None
    return found


def operator(tenant: Context, reason: str | None = None) -> Caller:
    return Caller(replace(tenant, reason=reason), Role.OPERATOR)


def runs(store: Store, tenant: Context) -> list[Run]:
    with store.transaction(tenant) as tx:
        return tx.fetch_all(Run, _RUNS)


def plans(store: Store, tenant: Context) -> list[Plan]:
    with store.transaction(tenant) as tx:
        return tx.fetch_all(Plan, _PLANS)


def audits(store: Store, tenant: Context) -> list[Audit]:
    with store.transaction(tenant) as tx:
        return tx.fetch_all(Audit, _AUDITS)


def with_rows(store: Store, tenant: Context, flow: Flow, *stores: str) -> None:
    """Gives the flow's definition a table of slices, a row per store."""
    with store.transaction(tenant) as tx:
        version = tx.fetch_one(
            VersionId,
            "SELECT package_version_id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": flow.id},
        )
        assert version is not None
        tx.insert(
            CATALOG_DEFINITION,
            {
                "package_version_id": version.package_version_id,
                "entry_id": flow.id,
                "name": flow.name,
                "definition": Jsonb({"settings": {}, "slices": [{"values": {"store": name}} for name in stores]}),
            },
        )


@dataclass(frozen=True)
class VersionId:
    package_version_id: UUID


# -- Run now --------------------------------------------------------------------------------


def test_run_now_adds_a_queued_run_started_by_hand(store: Store, tenant: Context, flow: Flow):
    [run_id] = run_now(store, operator(tenant), OPEN, flow.name)

    assert [(run.id, run.started_by, run.state, run.slice) for run in runs(store, tenant)] == [
        (run_id, "hand", "queued", None)
    ]


def test_run_now_queues_the_run_s_plan_at_the_flow_s_package_version(store: Store, tenant: Context, flow: Flow):
    [run_id] = run_now(store, operator(tenant), OPEN, flow.name)

    assert plans(store, tenant) == [Plan(run_id, "queued", None, flow.version)]


def test_run_now_is_audited_as_the_person_who_pressed_it(store: Store, tenant: Context, flow: Flow):
    run_now(store, operator(tenant), OPEN, flow.name)

    assert audits(store, tenant) == [Audit("fcon.run", "insert", tenant.actor, None)]


def test_run_now_of_a_flow_over_a_table_of_slices_starts_a_run_per_row(store: Store, tenant: Context, flow: Flow):
    with_rows(store, tenant, flow, "store-01", "store-02")

    started = run_now(store, operator(tenant), OPEN, flow.name)

    assert [(run.id, run.slice) for run in runs(store, tenant)] == [
        (started[0], {"store": "store-01"}),
        (started[1], {"store": "store-02"}),
    ]


def test_run_now_while_a_run_of_the_flow_is_going_queues_behind_it(store: Store, tenant: Context, flow: Flow):
    with store.transaction(tenant) as tx:
        going = add_run(tx, NewRun(flow.id, "hand", start_key="earlier"))
        assert going is not None
        add_task(tx, NewTask("plan", flow.id, flow.version, run_id=going))

    [run_id] = run_now(store, operator(tenant), OPEN, flow.name)

    assert plans(store, tenant)[1] == Plan(run_id, "waiting", "predecessor", flow.version)


def test_run_now_while_only_a_comparison_of_the_flow_is_going_starts_at_once(store: Store, tenant: Context, flow: Flow):
    """A run by hand is a poll, counted apart from the comparisons (several-triggers, design decision 2)."""
    with store.transaction(tenant) as tx:
        going = add_run(tx, NewRun(flow.id, "schedule", scheduled_at=datetime.now(UTC), is_comparison=True))
        assert going is not None
        add_task(tx, NewTask("plan", flow.id, flow.version, run_id=going))

    [run_id] = run_now(store, operator(tenant), OPEN, flow.name)

    assert plans(store, tenant)[1] == Plan(run_id, "queued", None, flow.version)


def test_a_second_run_now_of_a_flow_waits_for_the_first_then_queues_behind_it(
    store: Store, tenant: Context, flow: Flow
):
    """Two presses at once: the second decides only once the first committed, so it sees the first's run."""
    started: list[UUID] = []
    with store.transaction(tenant) as first:  # the first press, holding its lock on the flow until it commits
        first.execute(
            "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(id)s FOR UPDATE",
            {"id": flow.id},
        )
        second = threading.Thread(target=lambda: started.extend(run_now(store, operator(tenant), OPEN, flow.name)))
        second.start()
        second.join(1.5)
        assert second.is_alive(), "the second press decided while the first held the flow"
        going = add_run(first, NewRun(flow.id, "hand", start_key="first"))
        assert going is not None
        add_task(first, NewTask("plan", flow.id, flow.version, run_id=going))
    second.join(10)

    assert plans(store, tenant)[1] == Plan(started[0], "waiting", "predecessor", flow.version)


def test_run_now_of_a_flow_not_in_the_code_is_refused(store: Store, tenant: Context):
    with pytest.raises(NoSuchFlowError, match="no flow shop-flows.gone is in the code"):
        run_now(store, operator(tenant), OPEN, "shop-flows.gone")

    assert runs(store, tenant) == []


def test_a_viewer_s_run_now_is_refused(store: Store, tenant: Context, flow: Flow):
    with pytest.raises(NotAllowedError):
        run_now(store, Caller(tenant, Role.VIEWER), OPEN, flow.name)

    assert runs(store, tenant) == []


def test_run_now_in_a_protected_environment_needs_a_reason(store: Store, tenant: Context, flow: Flow):
    with pytest.raises(NeedsAReasonError):
        run_now(store, operator(tenant), PROTECTED, flow.name)

    assert runs(store, tenant) == []


def test_run_now_in_a_protected_environment_keeps_its_reason(store: Store, tenant: Context, flow: Flow):
    run_now(store, operator(tenant, REASON), PROTECTED, flow.name)

    assert audits(store, tenant) == [Audit("fcon.run", "insert", tenant.actor, REASON)]


# -- Cancel run -------------------------------------------------------------------------------


@pytest.fixture
def queued_run(store: Store, tenant: Context, flow: Flow) -> Run:
    run_now(store, operator(tenant), OPEN, flow.name)
    [run] = runs(store, tenant)
    return run


def test_cancel_cancels_the_run_at_the_version_read(store: Store, tenant: Context, queued_run: Run):
    cancel(store, operator(tenant), OPEN, queued_run.id, queued_run.row_version)

    assert [run.state for run in runs(store, tenant)] == ["cancelled"]


def test_a_cancel_of_a_run_changed_since_it_was_read_is_refused(store: Store, tenant: Context, queued_run: Run):
    cancel(store, operator(tenant), OPEN, queued_run.id, queued_run.row_version)

    with pytest.raises(ChangedBySomeoneElseError):
        cancel(store, operator(tenant), OPEN, queued_run.id, queued_run.row_version)


def test_a_viewer_s_cancel_is_refused(store: Store, tenant: Context, queued_run: Run):
    with pytest.raises(NotAllowedError):
        cancel(store, Caller(tenant, Role.VIEWER), OPEN, queued_run.id, queued_run.row_version)

    assert [run.state for run in runs(store, tenant)] == ["queued"]


def test_a_cancel_in_a_protected_environment_needs_a_reason(store: Store, tenant: Context, queued_run: Run):
    with pytest.raises(NeedsAReasonError):
        cancel(store, operator(tenant), PROTECTED, queued_run.id, queued_run.row_version)

    assert [run.state for run in runs(store, tenant)] == ["queued"]


def test_a_cancel_in_a_protected_environment_keeps_its_reason(store: Store, tenant: Context, queued_run: Run):
    cancel(store, operator(tenant, REASON), PROTECTED, queued_run.id, queued_run.row_version)

    assert audits(store, tenant)[-1] == Audit("fcon.run", "update", tenant.actor, REASON)
