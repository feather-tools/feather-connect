"""One run whole, as `fcon dev` shows it (dev-loop, design decision 3), and the API's two routes of it.

A run's counts come from its read tasks and the versions they made; its routes show the deliveries of
those versions, with what is set aside and what waits for approval; it is over once nothing of it
moves by itself. Each test's run is of a flow of its own, its read task given the sealed version by
hand, as the worker's read keeps its task's id on it.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

import psycopg
import pytest
from delivery_kit import fail
from fastapi.testclient import TestClient
from gate_kit import approve
from server_kit import Ledger, a_catalog, an_order, kept_of

from fcon_server.app import create_app
from fcon_server.dashboard import run_results
from fcon_server.dashboard.run_results import RunResult, run_result
from fcon_server.delivery import behind, listing, sending, starting
from fcon_server.delivery.holding import ToHold
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.events import claims
from fcon_server.signing import SecretKeys
from fcon_server.store.context import Context
from fcon_server.store.errors import NotFoundError
from fcon_server.store.tables import SET_ASIDE_RECORD
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, NotAllowedError, Role
from fcon_server.users.tenant import request_tenant

pytestmark = pytest.mark.database

KEYS = SecretKeys("a-test-secret-key-of-32-characters-or-more")
DEFAULT = Context(request_tenant(), "system:test", "test-run-results")
type MakeToken = Callable[..., str]
type Force = Callable[..., None]


@dataclass(frozen=True)
class Id:
    id: UUID


@dataclass
class Hub:
    """A flow of the test's own with the route `erp`, and a run of it whose read task made what is sealed."""

    store: Store
    context: Context
    erp: Ledger
    flow: str
    run_id: UUID
    read_id: UUID
    force_run: Force
    force_task: Force
    database_url: str

    def seal(self, *orders: dict[str, object]) -> UUID:
        """Seals the orders as the run's read; gives the erp's delivery."""
        delivery_id = self.erp.seal(*orders)
        with psycopg.connect(self.database_url) as connection:
            connection.execute(
                "UPDATE fcon.version SET read_id = %s WHERE id = (SELECT version_id FROM fcon.delivery WHERE id = %s)",
                [self.read_id, delivery_id],
            )
        return delivery_id

    def of_slice(self, delivery_id: UUID) -> None:
        """Gives the read task the delivery's slice, as a read has it."""
        self.force_task(self.context, self.read_id, partition_id=self.erp.read(delivery_id).partition_id)

    def tried_and_put_back(self, error: str) -> None:
        """Gives the read task a try that failed in a way that passes, so it is tried again."""
        with psycopg.connect(self.database_url) as connection:
            connection.execute(
                "INSERT INTO fcon.task_attempt (tenant_id, id, task_id, claim_token, attempt, outcome, error_class,"
                " error_message, started_at, ended_at, created_at, created_by) VALUES"
                " (%s, %s, %s, %s, 1, 'retried', 'passing', %s, now(), now(), now(), 'system:test')",
                [self.context.tenant_id, uuid4(), self.read_id, uuid4(), error],
            )

    def ended(self, run_state: str = "succeeded", **task: object) -> None:
        """Ends the read task, with `task`'s columns, and the run."""
        self.force_task(self.context, self.read_id, **{"state": "done", **task})
        self.force_run(self.context, self.run_id, state=run_state)

    def result(self) -> RunResult:
        return run_result(self.store, Caller(self.context, Role.OPERATOR), self.run_id)


@pytest.fixture
def open_hub(store: Store, force_run: Force, force_task: Force, database_url: str) -> Callable[[Context], Hub]:
    def make(context: Context) -> Hub:
        dataset_id, routes = a_catalog(store, context, {"erp": {}})
        erp = Ledger(store, context, dataset_id, routes["erp"])
        flow = erp.run(lambda tx: listing.route_name(tx, erp.route_id)).removesuffix("erp") + "orders-copy"
        with store.transaction(context) as tx:
            found = tx.fetch_one(
                Id, "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND name = %(name)s",
                {"name": flow},
            )  # fmt: skip
            assert found is not None
            run_id = add_run(tx, NewRun(found.id, "hand", start_key=str(uuid4())))
            assert run_id is not None
            read_id = add_task(tx, NewTask("read", found.id, "1.0", run_id=run_id))
            assert read_id is not None
        return Hub(store, context, erp, flow, run_id, read_id, force_run, force_task, database_url)

    return make


@pytest.fixture
def hub(open_hub: Callable[[Context], Hub], tenant: Context) -> Hub:
    return open_hub(tenant)


# -- the run -----------------------------------------------------------------------------------


def test_a_run_delivered_is_over_with_its_counts(hub: Hub):
    delivery_id = hub.seal(an_order(1001), an_order(1002))
    hub.erp.apply(delivery_id)
    hub.ended(records_read=5, records_unchanged=3)

    shown = hub.result()

    assert shown.is_over
    assert (shown.flow, shown.state, shown.code_version) == (hub.flow, "succeeded", "1.0")
    assert (shown.counts.read, shown.counts.added, shown.counts.unchanged) == (5, 2, 3)
    [erp] = shown.routes
    assert erp.name.endswith(".erp")
    assert [(each.id, each.state) for each in erp.deliveries] == [(delivery_id, "applied")]


def test_a_run_still_reading_is_not_over(hub: Hub):
    assert not hub.result().is_over


def test_a_run_whose_delivery_waits_its_turn_is_not_over(hub: Hub):
    hub.seal(an_order(1001))
    hub.ended()

    assert not hub.result().is_over


def test_a_run_whose_delivery_failed_is_over_and_says_why(hub: Hub):
    fail(hub.erp, hub.seal(an_order(1001)), "no answer")
    hub.ended()

    shown = hub.result()

    assert shown.is_over
    assert [(each.state, each.error) for each in shown.routes[0].deliveries] == [("failed", "no answer")]


def test_a_delivery_behind_a_failed_one_is_stuck_so_the_run_is_over(hub: Hub):
    fail(hub.erp, hub.erp.seal(an_order(1001)), "no answer")  # an earlier run's
    mine = hub.seal(an_order(1002))
    hub.ended()

    shown = hub.result()

    assert shown.is_over
    assert [(each.id, each.state, each.is_stuck) for each in shown.routes[0].deliveries] == [(mine, "waiting", True)]


def test_past_the_most_listed_a_failed_delivery_is_still_shown(hub: Hub, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(run_results, "MOST_LISTED", 1)
    hub.erp.apply(hub.seal(an_order(1001)))
    fail(hub.erp, hub.seal(an_order(1002)), "no answer")

    [erp] = hub.result().routes

    assert ([each.state for each in erp.deliveries], erp.delivery_count) == (["failed"], 2)


def test_past_the_most_listed_another_delivery_still_moving_is_said(hub: Hub, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(run_results, "MOST_LISTED", 1)
    fail(hub.erp, hub.erp.seal(an_order(1001)), "no answer")
    hub.erp.seal(an_order(1002, day="2026-10-19"))  # an earlier run's, of another slice, waiting its turn
    hub.ended()

    [erp] = hub.result().routes

    assert ([each.state for each in erp.others], erp.other_count, erp.is_others_moving) == (["failed"], 2, True)


def test_another_runs_delivery_is_not_shown(hub: Hub):
    hub.erp.apply(hub.erp.seal(an_order(1001)))
    hub.ended()

    shown = hub.result()

    assert (shown.routes[0].deliveries, shown.counts.added) == ((), 0)


def test_an_earlier_runs_failed_delivery_is_among_the_others(hub: Hub):
    fail(hub.erp, hub.erp.seal(an_order(1001)), "no answer")
    hub.erp.apply(hub.erp.seal(an_order(1002, day="2026-10-19")))
    hub.ended()

    [erp] = hub.result().routes

    assert ([(each.state, each.error) for each in erp.others], erp.other_count) == ([("failed", "no answer")], 1)
    assert not erp.is_others_moving


def test_the_whole_state_a_new_route_got_is_among_the_others(hub: Hub):
    hub.erp.apply(hub.seal(an_order(1001)))
    hub.erp.run(lambda tx: starting.start_route(tx, hub.erp.route_id, "added"))
    hub.ended()

    [erp] = hub.result().routes

    [first] = erp.others
    assert (first.state, first.is_moving, erp.is_others_moving, erp.first_received) == ("waiting", True, True, 0)
    hub.erp.apply(first.id)
    [erp] = hub.result().routes
    assert ([each.state for each in erp.others], erp.first_received) == (["applied"], 1)


def test_a_read_tried_again_says_its_last_error(hub: Hub):
    hub.tried_and_put_back("no answer")

    shown = hub.result()

    assert ([each.error for each in shown.tried_again], shown.failed) == (["no answer"], ())


def test_a_failed_read_says_its_error(hub: Hub):
    hub.ended("failed", state="failed")

    [failed] = hub.result().failed

    assert (failed.id, failed.kind) == (hub.read_id, "read")


def test_the_records_set_aside_are_shown_with_why(hub: Hub):
    delivery_id = hub.seal(an_order(1001), an_order(1002))
    row = {"dataset_id": hub.erp.dataset_id, "block_number": 0, "row_index": 0, "state": "open"}
    on_route = {"route_id": hub.erp.route_id, "delivery_id": delivery_id, "key": "1001"}
    why = {"reason_kind": "refused", "reason": "the name is too long"}
    with hub.store.transaction(hub.context) as tx:
        tx.insert(SET_ASIDE_RECORD, row | on_route | why)
        claims.set_aside(tx, hub.erp.dataset_id, "1002", ("fetch_failed", "no total"))  # as a read does
    hub.of_slice(delivery_id)

    shown = hub.result()

    assert [(each.key, each.reason) for each in shown.routes[0].set_aside] == [("1001", "the name is too long")]
    assert [(each.key, each.reason) for each in shown.set_aside_at_read] == [("1002", "no total")]
    assert shown.counts.set_aside == 2


def test_a_record_set_aside_at_read_after_the_run_ended_is_not_the_runs(hub: Hub):
    delivery_id = hub.seal(an_order(1001))
    hub.of_slice(delivery_id)
    with hub.store.transaction(hub.context) as tx:
        claims.set_aside(tx, hub.erp.dataset_id, "1001", ("fetch_failed", "no total"))
    hub.ended()
    hub.force_run(hub.context, hub.run_id, updated_at=datetime.now(UTC))
    with hub.store.transaction(hub.context) as tx:  # as a later run's read does
        claims.set_aside(tx, hub.erp.dataset_id, "1002", ("fetch_failed", "no total"))

    shown = hub.result()

    assert [each.key for each in shown.set_aside_at_read] == ["1001"]
    assert shown.counts.set_aside == 1


def test_a_route_the_code_no_longer_has_still_shows_the_runs_deliveries(hub: Hub):
    delivery_id = hub.seal(an_order(1001))
    hub.erp.apply(delivery_id)
    hub.ended()
    with psycopg.connect(hub.database_url) as connection:  # as a switch to a version without it does
        connection.execute("UPDATE fcon.catalog_entry SET is_in_code = false WHERE id = %s", [hub.erp.route_id])

    [erp] = hub.result().routes

    assert [each.id for each in erp.deliveries] == [delivery_id]
    assert erp.received == 1


def test_the_changes_waiting_for_approval_are_shown(hub: Hub):
    delivery_id = hub.seal(an_order(1001), an_order(1002))
    attempt = hub.erp.started(delivery_id)
    first = hub.erp.run(lambda tx: sending.block_changes(tx, attempt, 0).changes[0])
    hub.erp.take_out(attempt, ToHold(kept_of(first)))
    hub.erp.finish_without(attempt, first.key)
    hub.ended()

    shown = hub.result()

    assert [(each.key, each.op, each.waits_for) for each in shown.routes[0].holds] == [
        (first.key, "update", "approval")
    ]
    assert shown.routes[0].received == 1
    assert shown.counts.held == 1


def test_a_change_behind_one_that_waits_is_shown_but_not_counted_as_held(hub: Hub):
    first = hub.erp.started(hub.erp.seal(an_order(1001)))
    change = hub.erp.run(lambda tx: sending.block_changes(tx, first, 0).changes[0])
    hub.erp.take_out(first, ToHold(kept_of(change)))
    hub.erp.finish_without(first, change.key)
    mine = hub.erp.started(hub.seal(an_order(1001, amount="11.00")))
    hub.erp.run(lambda tx: behind.split_followers(tx, mine, sending.block_changes(tx, mine, 0).changes))
    hub.erp.finish_without(mine, change.key)
    hub.ended()

    shown = hub.result()

    assert [(each.key, each.waits_for) for each in shown.routes[0].holds if each.is_of_run] == [(change.key, "earlier")]
    assert (shown.routes[0].received, shown.routes[0].hold_count, shown.counts.held) == (0, 2, 0)


def test_a_record_an_earlier_run_left_set_aside_or_waiting_is_shown_as_its_own(hub: Hub):
    earlier = hub.erp.started(hub.erp.seal(an_order(1001), an_order(1002)))
    change = hub.erp.run(lambda tx: sending.block_changes(tx, earlier, 0).changes[0])
    hub.erp.take_out(earlier, ToHold(kept_of(change)))
    hub.erp.finish_without(earlier, change.key)
    row = {"dataset_id": hub.erp.dataset_id, "block_number": 0, "row_index": 0, "state": "open"}
    on_route = {"route_id": hub.erp.route_id, "delivery_id": earlier.delivery_id, "key": "1002"}
    with hub.store.transaction(hub.context) as tx:
        tx.insert(SET_ASIDE_RECORD, row | on_route | {"reason_kind": "refused", "reason": "too long"})
    hub.ended()

    shown = hub.result()

    [erp] = shown.routes
    assert [(each.key, each.is_of_run) for each in erp.set_aside] == [("1002", False)]
    assert [(each.key, each.is_of_run) for each in erp.holds] == [(change.key, False)]
    assert (erp.set_aside_count, shown.counts.set_aside, shown.counts.held) == (1, 0, 0)


def test_a_waiting_record_sent_later_is_the_runs_still(hub: Hub):
    attempt = hub.erp.started(hub.seal(an_order(1001), an_order(1002)))
    change = hub.erp.run(lambda tx: sending.block_changes(tx, attempt, 0).changes[0])
    hub.erp.take_out(attempt, ToHold(kept_of(change)))
    hub.erp.finish_without(attempt, change.key)
    approve(hub.erp)
    hub.ended()

    shown = hub.result()

    [erp] = shown.routes
    assert [each.state for each in erp.deliveries] == ["applied", "waiting"]
    assert (erp.others, erp.holds, shown.is_over) == ((), (), False)


def test_a_delivery_held_whole_counts_all_its_changes(hub: Hub):
    hub.erp.hold_whole(hub.seal(an_order(1001), an_order(1002)))
    hub.ended()

    shown = hub.result()

    assert (shown.is_over, shown.counts.held) == (True, 2)


def test_a_viewer_may_not_see_a_run_whole(hub: Hub):
    with pytest.raises(NotAllowedError):
        run_result(hub.store, Caller(hub.context, Role.VIEWER), hub.run_id)


def test_another_tenants_run_is_not_found(hub: Hub, store: Store):
    with pytest.raises(NotFoundError):
        run_result(store, Caller(Context("elsewhere", "system:test", "t"), Role.OPERATOR), hub.run_id)


# -- the API ------------------------------------------------------------------------------------


def as_(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_an_operators_token_starts_a_run_and_sees_it(
    api: TestClient, make_token: MakeToken, open_hub: Callable[[Context], Hub]
):
    flow = open_hub(DEFAULT).flow
    token = as_(make_token(Role.OPERATOR))

    started = api.post(f"/api/v1/flows/{flow}/runs", json={}, headers=token)
    [run_id] = started.json()["runs"]
    shown = api.get(f"/api/v1/runs/{run_id}", headers=token).json()

    assert started.status_code == 201
    assert (shown["flow"], shown["state"], shown["is_over"]) == (flow, "queued", False)


def test_a_viewers_token_may_not_start_a_run(
    api: TestClient, make_token: MakeToken, open_hub: Callable[[Context], Hub]
):
    flow = open_hub(DEFAULT).flow

    assert api.post(f"/api/v1/flows/{flow}/runs", json={}, headers=as_(make_token(Role.VIEWER))).status_code == 403


@pytest.mark.parametrize(
    ("flow", "status", "code"), [("shop.none", 404, "no-such-flow"), ("f" * 301, 422, "bad-request")]
)
def test_a_flow_the_code_has_not_is_refused(api: TestClient, make_token: MakeToken, flow: str, status: int, code: str):
    answered = api.post(f"/api/v1/flows/{flow}/runs", json={}, headers=as_(make_token(Role.OPERATOR)))

    assert (answered.status_code, answered.json()["error"]["code"]) == (status, code)


def test_a_protected_environment_needs_a_reason_to_start_a_run(
    database_url: str, make_token: MakeToken, open_hub: Callable[[Context], Hub]
):
    flow = open_hub(DEFAULT).flow
    app = create_app(database_url, keys=KEYS, environment="production", protected=True, pool_size=1)
    with TestClient(app) as api:
        answered = api.post(f"/api/v1/flows/{flow}/runs", json={}, headers=as_(make_token(Role.OPERATOR)))

    assert (answered.status_code, answered.json()["error"]["code"]) == (422, "needs-a-reason")
