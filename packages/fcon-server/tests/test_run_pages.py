"""The run pages through the whole app, signed in (basic-dashboard, design decisions 4, 6 and 7).

The overview, the runs narrowed and paged, a run, a task with its keys and log, a run's log
narrowed, Reload keeping the page's query, the sidebar, and not found for an id that is not one
or not the tenant's. The data is made in the pages' own tenant of a database of the test's own.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from uuid import UUID, uuid4

import psycopg
import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from fcon_server.app import create_app
from fcon_server.engine.claims import ClaimedTask
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.hosting.session import LogLine
from fcon_server.signing import SecretKeys
from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.migrate import upgrade
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.tables import CATALOG_ENTRY, PACKAGE_VERSION
from fcon_server.store.transaction import Store
from fcon_server.users.accounts import NewUser, add_user
from fcon_server.users.rights import Caller, Role
from fcon_server.users.tenant import request_tenant
from fcon_server.worker.heartbeats import start_worker
from fcon_server.worker.log_lines import TaskLogLines

pytestmark = pytest.mark.database

KEYS = SecretKeys("a-test-secret-key-of-32-characters-or-more")
PASSWORD = "blue-harbour-lamp"
NOW = datetime.now(UTC)


@dataclass(frozen=True)
class Site:
    """The test's database, its store in the pages' tenant, and a run of "shop.orders" with a plan and a retried read."""

    url: str
    store: Store
    context: Context
    run_id: UUID
    plan_id: UUID
    read_id: UUID


def _force(url: str, sql: str, *values: object) -> None:
    with psycopg.connect(url) as connection:
        connection.execute(sql, values)  # pyright: ignore[reportArgumentType]  # the tests' own fixed statements


@pytest.fixture
def site(empty_database_url: str) -> Site:
    url = empty_database_url
    upgrade(url, SystemClock())
    store = Store(OneConnectionEach(url, "fcon-test"), SystemClock(), new_id)
    context = Context(tenant_id=request_tenant(), actor="system:test", request_id="test-setup")
    add_user(store, Caller(context, Role.ADMINISTRATOR), NewUser("ann", PASSWORD))
    with store.transaction(context) as tx:
        version = tx.insert(PACKAGE_VERSION, {"package": "shop", "version": "1.0", "checksum": "0" * 64})
        flow = tx.insert(
            CATALOG_ENTRY,
            {
                "kind": "flow",
                "name": "shop.orders",
                "package": "shop",
                "package_version_id": version["id"],
                "is_in_code": True,
            },
        )
        flow_id = UUID(str(flow["id"]))
        run_id = add_run(tx, NewRun(flow_id=flow_id, started_by="hand", start_key="a"))
        assert run_id is not None
        plan_id = add_task(tx, NewTask("plan", flow_id, "1.0", run_id=run_id))
        read_id = add_task(tx, NewTask("read", flow_id, "1.0", run_id=run_id))
        assert plan_id is not None and read_id is not None
    for task_id, attempt, outcome, error in (
        (plan_id, 1, "done", None),
        (read_id, 1, "retried", "the source timed out"),
    ):
        _force(
            url,
            "INSERT INTO fcon.task_attempt (tenant_id, id, task_id, claim_token, attempt, outcome, error_class,"
            " error_message, started_at, ended_at, created_at, created_by)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'system:test')",
            context.tenant_id,
            new_id(),
            task_id,
            uuid4(),
            attempt,
            outcome,
            error and "passing",
            error,
            NOW,
            NOW,
            NOW,
        )
    _force(url, "UPDATE fcon.task SET state = 'done' WHERE id = %s", plan_id)
    _force(url, "UPDATE fcon.run SET state = 'failed', created_at = %s WHERE id = %s", NOW - timedelta(hours=1), run_id)
    claimed = ClaimedTask(
        context.tenant_id, read_id, "read", run_id, flow_id, "1.0", None, None, None, uuid4(), 1, 0, NOW, NOW
    )
    TaskLogLines(store, context, claimed).keep(
        [
            LogLine(NOW, "INFO", "shop.orders", "reading page 1"),
            LogLine(NOW, "WARNING", "shop.orders", "page 2 was slow"),
        ]
    )
    return Site(url, store, context, run_id, plan_id, read_id)


@pytest.fixture
def client(site: Site) -> Iterator[TestClient]:
    app = create_app(site.url, keys=KEYS, environment="staging", secure_cookies=False, pool_size=1)
    with TestClient(app) as client:
        form = BeautifulSoup(client.get("/sign-in").text, "html.parser")
        token = form.find("input", attrs={"name": "sign_in_token"})
        assert token is not None
        client.post("/sign-in", data={"username": "ann", "password": PASSWORD, "sign_in_token": token["value"]})
        yield client


def page(client: TestClient, path: str) -> BeautifulSoup:
    answer = client.get(path)
    assert answer.status_code == 200, (path, answer.status_code)
    return BeautifulSoup(answer.text, "html.parser")


def words(soup: BeautifulSoup, selector: str) -> list[str]:
    return [" ".join(each.get_text(" ", strip=True).split()) for each in soup.select(selector)]


def test_the_overview_counts_and_lists_the_failed_run(client: TestClient, site: Site) -> None:
    shown = page(client, "/")
    assert words(shown, "[data-tile=failed-runs] .tile-value") == ["1"]
    assert words(shown, "[data-tile=workers] .tile-value") == ["0 of 0"]
    assert [link["href"] for link in shown.select(".failed-lately a")] == [f"/runs/{site.run_id}"]
    assert words(shown, ".sidebar [aria-current=page]") == ["Overview"]
    assert "Nothing to watch yet" not in shown.get_text()


def test_the_runs_list_the_run_and_narrow_and_page(client: TestClient, site: Site) -> None:
    shown = page(client, "/runs")
    assert words(shown, "#runs tbody td:first-child") == ["shop.orders"]
    assert words(shown, ".sidebar [aria-current=page]") == ["Runs"]
    narrowed = page(client, "/runs?flow=shop.orders&state=succeeded")
    assert narrowed.select("#runs tbody tr") == []
    kept = [(each["name"], each["value"]) for each in narrowed.select("form.reload input")]
    assert kept == [("flow", "shop.orders"), ("state", "succeeded")]
    unknown = page(client, "/runs?flow=nobody&state=asleep&before=never")
    assert len(unknown.select("#runs tbody tr")) == 1
    older = page(client, "/runs?" + urlencode({"before": f"{(NOW + timedelta(days=1)).isoformat()}~{uuid4()}"}))
    assert words(older, ".paging a") == ["Newest runs"]


def test_a_full_comparison_is_marked_so_in_the_runs_list(client: TestClient, site: Site) -> None:
    _force(site.url, "UPDATE fcon.run SET is_comparison = true WHERE id = %s", site.run_id)

    assert words(page(client, "/runs"), "#runs tbody td:nth-child(3)") == ["hand, a full comparison"]


def test_a_run_shows_its_plan_as_one_line_and_its_read_with_why(client: TestClient, site: Site) -> None:
    shown = page(client, f"/runs/{site.run_id}")
    assert words(shown, ".run-state .badge") == ["failed"]
    assert words(shown, ".one-line") == ["Planned the run at its first try"]
    assert words(shown, "#run-tasks tbody tr") == ["Read queued 1 – the source timed out"]
    assert shown.select_one("a[href$='/log']") is not None


def test_a_task_shows_its_attempt_and_its_log(client: TestClient, site: Site) -> None:
    shown = page(client, f"/runs/{site.run_id}/tasks/{site.read_id}?keys=x&after=y")
    assert words(shown, "#task-attempts tbody tr")[0].endswith("retried passing: the source timed out")
    assert words(shown, ".log-message") == ["reading page 1", "page 2 was slow"]
    assert "This task read or sent no record." in shown.get_text()


def test_a_run_s_log_narrows_to_warnings_and_errors(client: TestClient, site: Site) -> None:
    whole = page(client, f"/runs/{site.run_id}/log")
    assert words(whole, ".log-message") == ["reading page 1", "page 2 was slow"]
    assert [link["href"] for link in whole.select(".log-task")] == [f"/runs/{site.run_id}/tasks/{site.read_id}"] * 2
    problems = page(client, f"/runs/{site.run_id}/log?problems=1")
    assert words(problems, ".log-message") == ["page 2 was slow"]


@pytest.mark.parametrize(
    "path",
    [
        "/runs/not-an-id",
        "/runs/{other}",
        "/runs/{run}/tasks/not-an-id",
        "/runs/{other}/tasks/{task}",
        "/runs/{other}/log",
    ],
)
def test_an_id_that_is_not_one_or_not_the_tenant_s_is_not_found(client: TestClient, site: Site, path: str) -> None:
    answer = client.get(path.format(other=uuid4(), run=site.run_id, task=site.read_id))
    assert answer.status_code == 404
    assert "Page not found" in answer.text


def test_every_page_loads_the_busy_script_and_the_policy_allows_it(client: TestClient, site: Site) -> None:
    answer = client.get("/runs")
    head = answer.text.split("</head>")[0]
    assert '<script src="/static/fcon.js"></script>' in head  # not deferred: it runs before any button shows
    assert "script-src 'self'" in answer.headers["content-security-policy"]
    assert client.get("/static/fcon.js").status_code == 200


# The warning when package hosts run unisolated (host-isolation, design decision 8).

UNISOLATED = "Package code is not isolated: it can read the worker's database password."


def _signed_in(app_client: TestClient, name: str) -> TestClient:
    """`app_client` signed in as the user `name`."""
    form = BeautifulSoup(app_client.get("/sign-in").text, "html.parser")
    token = form.find("input", attrs={"name": "sign_in_token"})
    assert token is not None
    app_client.post("/sign-in", data={"username": name, "password": PASSWORD, "sign_in_token": token["value"]})
    return app_client


def test_every_page_warns_an_operator_while_a_live_worker_runs_its_hosts_unisolated(
    client: TestClient, site: Site
) -> None:
    assert words(page(client, "/"), "main .unisolated") == []
    start_worker(site.store, site.context, "0.0.0", (), "unisolated")

    for path in ("/", "/runs", f"/runs/{site.run_id}"):
        assert words(page(client, path), "main .unisolated") == [UNISOLATED], path


def test_a_worker_running_its_hosts_isolated_brings_no_warning(client: TestClient, site: Site) -> None:
    start_worker(site.store, site.context, "0.0.0", (), "isolated")

    assert words(page(client, "/"), "main .unisolated") == []


def test_a_viewer_is_not_warned(site: Site) -> None:
    add_user(site.store, Caller(site.context, Role.ADMINISTRATOR), NewUser("vic", PASSWORD, Role.VIEWER))
    _force(site.url, "UPDATE fcon.user SET must_choose_password = false")  # signs in straight to the pages
    start_worker(site.store, site.context, "0.0.0", (), "unisolated")
    app = create_app(site.url, keys=KEYS, environment="staging", secure_cookies=False, pool_size=1)

    with TestClient(app) as app_client:
        shown = page(_signed_in(app_client, "vic"), "/")

    assert words(shown, ".who") == ["vic · viewer"]
    assert words(shown, "main .unisolated") == []
