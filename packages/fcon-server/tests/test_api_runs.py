"""Status, runs, a task and its retry through the API (server-commands, design decisions 5 and 6).

The status names the environment and each flow in the code with its last run; the runs come
newest first, each with its failed tasks; a retry goes through the engine's `retry_task` at the
row version read, for an operator, with a reason in a protected environment. The API's requests
work in the tenant `default`, which the session's tests share: each test makes flows of its own.
"""

import secrets
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from server_kit import a_delivery

from fcon_server.app import create_app
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.tasks import NewTask, TaskKind, add_task
from fcon_server.signing import SecretKeys
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Role
from fcon_server.users.tenant import request_tenant

pytestmark = pytest.mark.database

KEYS = SecretKeys("a-test-secret-key-of-32-characters-or-more")
DEFAULT = Context(request_tenant(), "system:test", "test-runs")
type MakeToken = Callable[..., str]
type Force = Callable[..., None]


@dataclass(frozen=True)
class Flow:
    """A flow of the test's own in the tenant `default`: its id and full name."""

    id: UUID
    name: str


@dataclass(frozen=True)
class Named:
    name: str


@pytest.fixture
def flow(store: Store, new_flow: Callable[[Context], UUID]) -> Flow:
    flow_id = new_flow(DEFAULT)
    with store.transaction(DEFAULT) as tx:
        [found] = tx.fetch_all(
            Named,
            "SELECT name FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": flow_id},
        )
    return Flow(flow_id, found.name)


def a_run(store: Store, flow: Flow) -> UUID:
    with store.transaction(DEFAULT) as tx:
        run_id = add_run(tx, NewRun(flow.id, "hand", start_key=secrets.token_hex(4)))
    assert run_id is not None
    return run_id


def a_task(store: Store, flow: Flow, run_id: UUID, kind: TaskKind = "read") -> UUID:
    with store.transaction(DEFAULT) as tx:
        delivery = a_delivery(tx) if kind == "deliver" else None
        task_id = add_task(tx, NewTask(kind, flow.id, "1.0", run_id=run_id, delivery_id=delivery))
    assert task_id is not None
    return task_id


def failed(force_task: Force, task_id: UUID) -> None:
    force_task(DEFAULT, task_id, state="failed")


def as_(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def audit(database_url: str, row_key: str) -> list[tuple[object, ...]]:
    with psycopg.connect(database_url) as connection:
        return connection.execute(
            "SELECT action, created_by, reason FROM fcon.audit WHERE table_name = 'fcon.task' AND row_key = %s"
            " ORDER BY created_at",
            [row_key],
        ).fetchall()


# -- status ----------------------------------------------------------------------


def test_the_status_names_the_environment(api: TestClient, make_token: MakeToken):
    answer = api.get("/api/v1/status", headers=as_(make_token(Role.VIEWER))).json()

    assert (answer["environment"], answer["protected"]) == ("staging", False)


def test_the_status_shows_a_flows_last_run(
    api: TestClient, make_token: MakeToken, store: Store, flow: Flow, force_run: Force
):
    a_run(store, flow)
    last = a_run(store, flow)
    force_run(DEFAULT, last, state="failed")

    answer = api.get("/api/v1/status", headers=as_(make_token(Role.VIEWER))).json()

    [shown] = [each for each in answer["flows"] if each["name"] == flow.name]
    assert shown["last_run_state"] == "failed"


def test_the_status_shows_a_flow_never_run_without_a_run(api: TestClient, make_token: MakeToken, flow: Flow):
    answer = api.get("/api/v1/status", headers=as_(make_token(Role.VIEWER))).json()

    [shown] = [each for each in answer["flows"] if each["name"] == flow.name]
    assert (shown["last_run_state"], shown["last_run_at"]) == (None, None)


def test_the_status_counts_the_live_workers(api: TestClient, make_token: MakeToken):
    assert isinstance(api.get("/api/v1/status", headers=as_(make_token(Role.VIEWER))).json()["live_workers"], int)


# -- runs ------------------------------------------------------------------------


def test_the_runs_come_newest_first(api: TestClient, make_token: MakeToken, store: Store, flow: Flow):
    first, second = a_run(store, flow), a_run(store, flow)

    answer = api.get("/api/v1/runs", params={"flow": flow.name}, headers=as_(make_token(Role.VIEWER))).json()

    assert [run["id"] for run in answer["runs"]] == [str(second), str(first)]


def test_a_run_shows_its_failed_tasks(
    api: TestClient, make_token: MakeToken, store: Store, flow: Flow, force_task: Force
):
    run_id = a_run(store, flow)
    a_task(store, flow, run_id, "plan")
    read = a_task(store, flow, run_id)
    failed(force_task, read)

    answer = api.get("/api/v1/runs", params={"flow": flow.name}, headers=as_(make_token(Role.VIEWER))).json()

    assert answer["runs"][0]["failed_tasks"] == [{"id": str(read), "kind": "read", "row_version": 1}]


def test_a_skipped_run_shows_why_with_its_scheduled_time(
    api: TestClient, make_token: MakeToken, store: Store, flow: Flow
):
    with store.transaction(DEFAULT) as tx:
        at = datetime(2026, 12, 8, 12, tzinfo=UTC)
        add_run(tx, NewRun(flow.id, "schedule", scheduled_at=at, skip_reason="flow switched off"))

    answer = api.get("/api/v1/runs", params={"flow": flow.name}, headers=as_(make_token(Role.VIEWER))).json()

    [run] = answer["runs"]
    assert (run["started_by"], run["scheduled_at"], run["state"], run["skip_reason"]) == (
        "schedule",
        "2026-12-08T12:00:00Z",
        "skipped",
        "flow switched off",
    )


def test_a_run_not_skipped_shows_no_reason(api: TestClient, make_token: MakeToken, store: Store, flow: Flow):
    a_run(store, flow)

    answer = api.get("/api/v1/runs", params={"flow": flow.name}, headers=as_(make_token(Role.VIEWER))).json()

    assert (answer["runs"][0]["skip_reason"], answer["runs"][0]["scheduled_at"]) == (None, None)


def test_the_runs_are_of_the_flow_asked_for(
    api: TestClient, make_token: MakeToken, store: Store, flow: Flow, new_flow: Callable[[Context], UUID]
):
    a_run(store, flow)
    a_run(store, Flow(new_flow(DEFAULT), "another"))

    answer = api.get("/api/v1/runs", params={"flow": flow.name}, headers=as_(make_token(Role.VIEWER))).json()

    assert {run["flow"] for run in answer["runs"]} == {flow.name}


def test_the_runs_are_as_many_as_asked_for(api: TestClient, make_token: MakeToken, store: Store, flow: Flow):
    for _ in range(3):
        a_run(store, flow)

    answer = api.get("/api/v1/runs", params={"limit": 2}, headers=as_(make_token(Role.VIEWER))).json()

    assert len(answer["runs"]) == 2


@pytest.mark.parametrize("limit", [0, 101])
def test_the_runs_asked_for_are_1_to_100(api: TestClient, make_token: MakeToken, limit: int):
    answer = api.get("/api/v1/runs", params={"limit": limit}, headers=as_(make_token(Role.VIEWER)))

    assert (answer.status_code, answer.json()["error"]["code"]) == (422, "bad-request")


@pytest.mark.parametrize(
    "flow", ["shop.orders\x00-sync", "shop.orders\x1b-sync", "x" * 301], ids=["nul", "control", "long"]
)
def test_the_flow_asked_for_is_a_short_plain_text(api: TestClient, make_token: MakeToken, flow: str):
    answer = api.get("/api/v1/runs", params={"flow": flow}, headers=as_(make_token(Role.VIEWER)))

    assert (answer.status_code, answer.json()["error"]["code"]) == (422, "bad-request")


# -- a task and its retry ------------------------------------------------------------


def test_a_task_shows_its_state_and_row_version(
    api: TestClient, make_token: MakeToken, store: Store, flow: Flow, force_task: Force
):
    read = a_task(store, flow, a_run(store, flow))
    failed(force_task, read)

    answer = api.get(f"/api/v1/tasks/{read}", headers=as_(make_token(Role.VIEWER))).json()

    assert answer == {"id": str(read), "kind": "read", "state": "failed", "row_version": 1, "flow": flow.name}


def test_a_task_no_one_made_is_not_found(api: TestClient, make_token: MakeToken):
    answer = api.get(f"/api/v1/tasks/{uuid4()}", headers=as_(make_token(Role.VIEWER)))

    assert (answer.status_code, answer.json()["error"]["code"]) == (404, "not-found")


@pytest.fixture
def failed_delivery(store: Store, flow: Flow, force_task: Force) -> UUID:
    """A failed deliver task of the test's flow: one an operator may retry."""
    task_id = a_task(store, flow, a_run(store, flow), "deliver")
    failed(force_task, task_id)
    return task_id


def test_an_operator_retries_a_failed_task(api: TestClient, make_token: MakeToken, failed_delivery: UUID):
    answer = api.post(
        f"/api/v1/tasks/{failed_delivery}/retry", json={"row_version": 1}, headers=as_(make_token(Role.OPERATOR))
    )

    assert (answer.status_code, answer.json()["state"], answer.json()["row_version"]) == (200, "queued", 2)


def test_the_retry_is_audited_as_the_token(
    api: TestClient, make_token: MakeToken, failed_delivery: UUID, database_url: str
):
    api.post(f"/api/v1/tasks/{failed_delivery}/retry", json={"row_version": 1}, headers=as_(make_token(Role.OPERATOR)))

    [(action, by, _)] = [each for each in audit(database_url, str(failed_delivery)) if each[0] == "update"]
    assert (action, str(by).startswith("token:")) == ("update", True)


def test_a_viewer_cannot_retry(api: TestClient, make_token: MakeToken, failed_delivery: UUID):
    answer = api.post(
        f"/api/v1/tasks/{failed_delivery}/retry", json={"row_version": 1}, headers=as_(make_token(Role.VIEWER))
    )

    assert (answer.status_code, answer.json()["error"]) == (
        403,
        {
            "code": "not-allowed",
            "message": "only an operator or above may retry tasks",
            "fix": "Ask an administrator for a token with that role.",
        },
    )


def test_a_task_changed_since_it_was_read_is_not_retried(api: TestClient, make_token: MakeToken, failed_delivery: UUID):
    answer = api.post(
        f"/api/v1/tasks/{failed_delivery}/retry", json={"row_version": 7}, headers=as_(make_token(Role.OPERATOR))
    )

    assert (answer.status_code, answer.json()["error"]["code"]) == (409, "changed-by-someone-else")


def test_a_task_that_cannot_be_retried_says_why(
    api: TestClient, make_token: MakeToken, store: Store, flow: Flow, force_task: Force
):
    read = a_task(store, flow, a_run(store, flow))
    failed(force_task, read)

    answer = api.post(f"/api/v1/tasks/{read}/retry", json={"row_version": 1}, headers=as_(make_token(Role.OPERATOR)))

    assert (answer.status_code, answer.json()["error"]["code"]) == (409, "not-retryable")


def test_retrying_a_task_no_one_made_is_not_found(api: TestClient, make_token: MakeToken):
    answer = api.post(f"/api/v1/tasks/{uuid4()}/retry", json={"row_version": 1}, headers=as_(make_token(Role.OPERATOR)))

    assert (answer.status_code, answer.json()["error"]["code"]) == (404, "not-found")


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"row_version": "1"},
        {"row_version": True},
        {"row_version": 1, "reason": 5},
        {"row_version": 1, "reason": "x" * 501},
        {"row_version": 1, "reason": "the shop's server\x00 is back"},
        {"row_version": 1, "reason": "the shop's server\n is back"},
    ],
    ids=["no-version", "text-version", "true-version", "number-reason", "long-reason", "nul-reason", "control-reason"],
)
def test_a_retry_takes_a_row_version_and_a_short_reason(
    api: TestClient, make_token: MakeToken, failed_delivery: UUID, body: dict[str, object]
):
    answer = api.post(f"/api/v1/tasks/{failed_delivery}/retry", json=body, headers=as_(make_token(Role.OPERATOR)))

    assert (answer.status_code, answer.json()["error"]["code"]) == (422, "bad-request")


@pytest.fixture
def production(database_url: str) -> Iterator[TestClient]:
    """A client of the whole app as the protected environment "production"."""
    app = create_app(database_url, keys=KEYS, environment="production", protected=True, pool_size=1)
    with TestClient(app) as client:
        yield client


def test_a_protected_environment_says_so(production: TestClient, make_token: MakeToken):
    assert production.get("/api/v1/status", headers=as_(make_token(Role.VIEWER))).json()["protected"] is True


@pytest.mark.parametrize("reason", [None, "  "], ids=["none", "blank"])
def test_a_protected_environment_refuses_a_retry_without_a_reason(
    production: TestClient, make_token: MakeToken, failed_delivery: UUID, reason: str | None
):
    answer = production.post(
        f"/api/v1/tasks/{failed_delivery}/retry",
        json={"row_version": 1, "reason": reason},
        headers=as_(make_token(Role.OPERATOR)),
    )

    assert (answer.status_code, answer.json()["error"]) == (
        422,
        {
            "code": "needs-a-reason",
            "message": "production needs a reason for every change",
            "fix": "Say why with --reason.",
        },
    )


def test_the_refusal_for_want_of_a_reason_is_audited(
    production: TestClient, make_token: MakeToken, failed_delivery: UUID, database_url: str
):
    production.post(
        f"/api/v1/tasks/{failed_delivery}/retry", json={"row_version": 1}, headers=as_(make_token(Role.OPERATOR))
    )

    assert [each[0] for each in audit(database_url, str(failed_delivery))] == ["refused"]


def test_the_retrys_audit_record_keeps_the_reason(
    production: TestClient, make_token: MakeToken, failed_delivery: UUID, database_url: str
):
    production.post(
        f"/api/v1/tasks/{failed_delivery}/retry",
        json={"row_version": 1, "reason": "the shop's server is back"},
        headers=as_(make_token(Role.OPERATOR)),
    )

    assert [(each[0], each[2]) for each in audit(database_url, str(failed_delivery))] == [
        ("update", "the shop's server is back")
    ]


def test_a_run_lists_its_tasks_waiting_for_a_budget(
    api: TestClient, make_token: MakeToken, store: Store, flow: Flow, database_url: str
):
    task_id = a_task(store, flow, a_run(store, flow))
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "UPDATE fcon.task SET state = 'waiting', waiting_reason = 'budget', waits_for_budget = 'shop-api',"
            " not_before = '2099-01-01T14:05:00Z' WHERE id = %s",
            [task_id],
        )

    runs = api.get(f"/api/v1/runs?flow={flow.name}", headers=as_(make_token(Role.VIEWER))).json()["runs"]

    assert runs[0]["waiting_tasks"] == [
        {"id": str(task_id), "kind": "read", "budget": "shop-api", "until": "2099-01-01T14:05:00Z"}
    ]
