"""Tests of `fcon status`, `fcon runs` and `fcon retry` against a real server (server-commands, design decisions 4 to 6).

Each test starts the whole server on this machine (`serve`), on the session's database, where the
API works in the tenant `default`; tokens and flows are each test's own. The command answers as
text, or `--json` in the project commands' form; 0 when fine, 2 for a problem a person fixes.
"""

import json
import secrets
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from server_kit import a_delivery

from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.tasks import NewTask, TaskKind, add_task
from fcon_server.store.context import Context
from fcon_server.store.tables import CATALOG_ENTRY, PACKAGE_VERSION
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Role
from fcon_server.users.tenant import request_tenant

pytestmark = pytest.mark.database

DEFAULT = Context(request_tenant(), "system:test", "test-server-commands")
type Fcon = Callable[..., tuple[int, str]]
type Serve = Callable[..., str]


@pytest.fixture
def staging(serve: Serve, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch) -> Callable[[Role], None]:
    """Starts "staging" and gives a setter of the user's token for it, with the role given."""
    monkeypatch.setenv("FCON_ENV_STAGING_URL", serve())

    def with_token(role: Role) -> None:
        monkeypatch.setenv("FCON_ENV_STAGING_TOKEN", make_token(role))

    return with_token


def a_flow(store: Store) -> str:
    """A flow of the test's own in the tenant `default`; gives its name, `<package>.orders-sync`."""
    package = f"shop-{secrets.token_hex(3)}"
    with store.transaction(DEFAULT) as tx:
        version = tx.insert(PACKAGE_VERSION, {"package": package, "version": "1.0", "checksum": "0" * 64})
        tx.insert(
            CATALOG_ENTRY,
            {
                "kind": "flow",
                "name": f"{package}.orders-sync",
                "package": package,
                "package_version_id": version["id"],
                "is_in_code": True,
            },
        )
    return f"{package}.orders-sync"


def flow_id(database_url: str, name: str) -> UUID:
    with psycopg.connect(database_url) as connection:
        found = connection.execute(
            "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %s AND name = %s", [DEFAULT.tenant_id, name]
        ).fetchone()
    assert found is not None and isinstance(found[0], UUID)
    return found[0]


def failed_task(store: Store, database_url: str, flow: str, kind: TaskKind = "read") -> UUID:
    """A run of the flow, failed in a task of `kind`; gives the task's id."""
    the_flow = flow_id(database_url, flow)
    with store.transaction(DEFAULT) as tx:
        run_id = add_run(tx, NewRun(the_flow, "hand", start_key=secrets.token_hex(4)))
        task_id = add_task(
            tx, NewTask(kind, the_flow, "1.0", run_id=run_id, delivery_id=a_delivery(tx) if kind == "deliver" else None)
        )
    with psycopg.connect(database_url) as connection:
        connection.execute("UPDATE fcon.run SET state = 'failed' WHERE id = %s", [run_id])
        connection.execute("UPDATE fcon.task SET state = 'failed' WHERE id = %s", [task_id])
    assert task_id is not None
    return task_id


def as_json(output: str) -> dict[str, Any]:
    return json.loads(output)


# -- status ----------------------------------------------------------------------


def test_the_status_names_the_environment(fcon: Fcon, staging: Callable[[Role], None]):
    staging(Role.DEVELOPER)

    code, output = fcon("status", "--env", "staging", "--json")

    assert (code, as_json(output)["environment"]) == (0, "staging")


def test_the_status_answers_in_the_project_commands_form(fcon: Fcon, staging: Callable[[Role], None]):
    staging(Role.VIEWER)

    answer = as_json(fcon("status", "--env", "staging", "--json")[1])

    assert {key: answer[key] for key in ("schema", "command", "ok", "exit_code", "findings")} == {
        "schema": 1,
        "command": "status",
        "ok": True,
        "exit_code": 0,
        "findings": [],
    }


def test_the_status_shows_a_flows_failed_run(
    fcon: Fcon, staging: Callable[[Role], None], store: Store, database_url: str
):
    staging(Role.VIEWER)
    flow = a_flow(store)
    failed_task(store, database_url, flow)

    code, output = fcon("status", "--env", "staging")

    [line] = [line for line in output.splitlines() if line.startswith(flow)]
    assert (code, output.splitlines()[0], line.split()[1]) == (0, "staging, not protected: 0 live workers.", "failed")


def test_a_flow_never_run_shows_no_run(fcon: Fcon, staging: Callable[[Role], None], store: Store):
    staging(Role.VIEWER)
    flow = a_flow(store)

    output = fcon("status", "--env", "staging")[1]

    assert [line.split() for line in output.splitlines() if line.startswith(flow)] == [[flow, "none"]]


def test_a_protected_environment_says_so(
    fcon: Fcon, serve: Serve, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("FCON_ENV_PRODUCTION_URL", serve("production", protected=True))
    monkeypatch.setenv("FCON_ENV_PRODUCTION_TOKEN", make_token(Role.VIEWER))

    output = fcon("status", "--env", "production")[1]

    assert output.splitlines()[0] == "production, protected: 0 live workers."


def test_a_revoked_token_is_not_valid(fcon: Fcon, staging: Callable[[Role], None], monkeypatch: pytest.MonkeyPatch):
    staging(Role.VIEWER)
    monkeypatch.setenv("FCON_ENV_STAGING_TOKEN", "fcon_" + "x" * 43)

    code, output = fcon("status", "--env", "staging")

    assert (code, output.splitlines()[0]) == (
        2,
        "error: environment staging: the token is not valid for staging [token-not-valid].",
    )


def test_a_plain_http_address_elsewhere_is_refused_before_sending(fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FCON_ENV_STAGING_URL", "http://staging.example.com")
    monkeypatch.setenv("FCON_ENV_STAGING_TOKEN", "fcon_" + "x" * 43)

    code, output = fcon("status", "--env", "staging", "--json")

    assert (code, as_json(output)["findings"][0]["code"]) == (2, "address-not-https")


def test_the_environment_must_be_named(fcon: Fcon):
    code, output = fcon("status", "--json")

    assert (code, as_json(output)["findings"][0]["code"]) == (2, "usage")


# -- runs ------------------------------------------------------------------------


def test_the_runs_show_the_failed_run_first_with_its_failed_task(
    fcon: Fcon, staging: Callable[[Role], None], store: Store, database_url: str
):
    staging(Role.VIEWER)
    flow = a_flow(store)
    failed_task(store, database_url, flow, "plan")
    read = failed_task(store, database_url, flow)

    code, output = fcon("runs", "--env", "staging", "--flow", flow, "--json")

    first = as_json(output)["runs"][0]
    assert (code, first["state"], first["failed_tasks"]) == (
        0,
        "failed",
        [{"id": str(read), "kind": "read", "row_version": 1}],
    )


def test_the_runs_as_text_name_each_failed_task(
    fcon: Fcon, staging: Callable[[Role], None], store: Store, database_url: str
):
    staging(Role.VIEWER)
    flow = a_flow(store)
    read = failed_task(store, database_url, flow)

    lines = fcon("runs", "--env", "staging", "--flow", flow)[1].splitlines()

    assert (lines[0].split(), lines[1].split()[3:5], lines[2]) == (
        ["WHEN", "FLOW", "STATE", "RUN"],
        [flow, "failed"],
        f"  failed read task {read}: fcon retry {read} --env staging",
    )


def test_the_runs_as_text_say_a_task_waits_for_a_budget(
    fcon: Fcon, staging: Callable[[Role], None], store: Store, database_url: str
):
    staging(Role.VIEWER)
    flow = a_flow(store)
    read = failed_task(store, database_url, flow)
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "UPDATE fcon.run SET state = 'running' FROM fcon.task WHERE fcon.run.id = fcon.task.run_id AND fcon.task.id = %s",
            [read],
        )
        connection.execute(
            "UPDATE fcon.task SET state = 'waiting', waiting_reason = 'budget', waits_for_budget = 'shop-api',"
            " not_before = '2026-12-21T14:05:00Z' WHERE id = %s",
            [read],
        )

    lines = fcon("runs", "--env", "staging", "--flow", flow)[1].splitlines()

    assert lines[2] == f"  waiting read task {read}: waiting for budget shop-api until 2026-12-21 14:05 UTC"


def skipped_run(store: Store, database_url: str, flow: str) -> None:
    """A start of the flow at noon on 8 December 2026, skipped as switched off."""
    at = datetime(2026, 12, 8, 12, tzinfo=UTC)
    with store.transaction(DEFAULT) as tx:
        add_run(tx, NewRun(flow_id(database_url, flow), "schedule", scheduled_at=at, skip_reason="flow switched off"))


def test_the_runs_as_text_say_why_a_run_was_skipped(
    fcon: Fcon, staging: Callable[[Role], None], store: Store, database_url: str
):
    staging(Role.VIEWER)
    flow = a_flow(store)
    skipped_run(store, database_url, flow)

    lines = fcon("runs", "--env", "staging", "--flow", flow)[1].splitlines()

    assert (lines[1].split()[3:5], lines[2]) == ([flow, "skipped"], "  skipped: flow switched off")


def test_the_runs_as_json_say_why_a_run_was_skipped(
    fcon: Fcon, staging: Callable[[Role], None], store: Store, database_url: str
):
    staging(Role.VIEWER)
    flow = a_flow(store)
    skipped_run(store, database_url, flow)

    [run] = as_json(fcon("runs", "--env", "staging", "--flow", flow, "--json")[1])["runs"]

    assert (run["started_by"], run["skip_reason"]) == ("schedule", "flow switched off")


def test_no_runs_says_so(fcon: Fcon, staging: Callable[[Role], None]):
    staging(Role.VIEWER)

    assert fcon("runs", "--env", "staging", "--flow", "no-such.flow")[1] == "no runs.\n"


def test_the_runs_asked_for_are_as_many_as_said(
    fcon: Fcon, staging: Callable[[Role], None], store: Store, database_url: str
):
    staging(Role.VIEWER)
    flow = a_flow(store)
    for _ in range(3):
        failed_task(store, database_url, flow)

    assert len(as_json(fcon("runs", "--env", "staging", "--flow", flow, "--limit", "2", "--json")[1])["runs"]) == 2


@pytest.mark.parametrize("limit", ["0", "101", "many"])
def test_the_runs_asked_for_are_1_to_100(fcon: Fcon, limit: str):
    code, output = fcon("runs", "--env", "staging", "--limit", limit, "--json")

    assert (code, as_json(output)["findings"][0]["code"]) == (2, "usage")


# -- retry ------------------------------------------------------------------------


def test_an_operator_retries_a_failed_task(
    fcon: Fcon, staging: Callable[[Role], None], store: Store, database_url: str
):
    staging(Role.OPERATOR)
    task = failed_task(store, database_url, a_flow(store), "deliver")

    code, output = fcon("retry", str(task), "--env", "staging")

    assert (code, output) == (0, f"the deliver task {task} is queued to run again.\n")


def test_a_retry_answers_the_task_in_json(fcon: Fcon, staging: Callable[[Role], None], store: Store, database_url: str):
    staging(Role.OPERATOR)
    task = failed_task(store, database_url, a_flow(store), "deliver")

    answer = as_json(fcon("retry", str(task), "--env", "staging", "--json")[1])

    assert (answer["task"]["id"], answer["task"]["state"]) == (str(task), "queued")


def test_a_viewer_cannot_retry(fcon: Fcon, staging: Callable[[Role], None], store: Store, database_url: str):
    staging(Role.VIEWER)
    task = failed_task(store, database_url, a_flow(store), "deliver")

    code, output = fcon("retry", str(task), "--env", "staging")

    assert (code, output.splitlines()) == (
        2,
        [
            "error: environment staging: only an operator or above may retry tasks [not-allowed].",
            "  Ask an administrator for a token with that role.",
        ],
    )


def test_retrying_a_task_no_one_made_says_so(fcon: Fcon, staging: Callable[[Role], None]):
    staging(Role.OPERATOR)

    code, output = fcon("retry", str(uuid4()), "--env", "staging", "--json")

    assert (code, as_json(output)["findings"][0]["code"]) == (2, "not-found")


def test_a_task_id_is_a_uuid(fcon: Fcon):
    code, output = fcon("retry", "42", "--env", "staging", "--json")

    assert (code, as_json(output)["findings"][0]["code"]) == (2, "usage")


@pytest.fixture
def production(serve: Serve, make_token: Callable[..., str], monkeypatch: pytest.MonkeyPatch) -> None:
    """The protected environment "production", and an operator's token for it."""
    monkeypatch.setenv("FCON_ENV_PRODUCTION_URL", serve("production", protected=True))
    monkeypatch.setenv("FCON_ENV_PRODUCTION_TOKEN", make_token(Role.OPERATOR))


@pytest.mark.usefixtures("production")
def test_a_protected_environment_needs_a_reason(fcon: Fcon, store: Store, database_url: str):
    task = failed_task(store, database_url, a_flow(store), "deliver")

    code, output = fcon("retry", str(task), "--env", "production")

    assert (code, output.splitlines()[0]) == (
        2,
        "error: environment production: production needs a reason for every change [needs-a-reason].",
    )


@pytest.mark.usefixtures("production")
def test_the_reason_goes_on_the_retrys_audit_record(fcon: Fcon, store: Store, database_url: str):
    task = failed_task(store, database_url, a_flow(store), "deliver")

    fcon("retry", str(task), "--env", "production", "--reason", "the shop's server is back")

    with psycopg.connect(database_url) as connection:
        reasons = connection.execute(
            "SELECT reason FROM fcon.audit WHERE table_name = 'fcon.task' AND row_key = %s AND action = 'update'",
            [str(task)],
        ).fetchall()
    assert reasons == [("the shop's server is back",)]
