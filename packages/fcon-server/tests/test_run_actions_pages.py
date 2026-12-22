"""Run now, Cancel run and Retry on the run pages, through the whole app (run-actions, design decision 2).

Each button is shown to an operator where its thing is, posts the version the page read, and is
answered with a redirect to the page of what it changed; a refusal with the page itself and its
text in an alert: 400 (a reason needed, a flow not in the code), 409 (changed since read, a move
the engine refuses), 403 for a viewer, who sees no button. In a protected environment each form
has a Reason field. The data is made in the pages' own tenant of a database of the test's own.
"""

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from uuid import UUID

import psycopg
import pytest
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient
from install_kit import a_version
from psycopg.types.json import Jsonb
from server_kit import a_delivery

from fcon_server.app import create_app
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.gate import FORM_TOKEN_FIELD
from fcon_server.signing import SecretKeys
from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.migrate import upgrade
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.tables import CATALOG_DEFINITION, CATALOG_ENTRY, PACKAGE_VERSION
from fcon_server.store.transaction import Store
from fcon_server.users.accounts import NewUser, add_user
from fcon_server.users.rights import Caller, Role
from fcon_server.users.tenant import request_tenant

pytestmark = pytest.mark.database

KEYS = SecretKeys("a-test-secret-key-of-32-characters-or-more")
PASSWORD = "blue-harbour-lamp"
FLOW = "shop.orders"
SLICED = "shop.sales"


@dataclass(frozen=True)
class Site:
    """The test's database: a running run of "shop.orders" with a failed deliver task; an operator and a viewer."""

    url: str
    run_id: UUID
    deliver_id: UUID
    day_run_id: UUID


def _force(url: str, sql: str, *values: object) -> None:
    with psycopg.connect(url) as connection:
        connection.execute(sql, values)  # pyright: ignore[reportArgumentType]  # the tests' own fixed statements


def _flow(store: Store, context: Context, name: str, version: str, slices: list[str] | None = None) -> UUID:
    """Records the flow `name` of the package "shop" in a version of its own, over a table of `slices` if given."""
    with store.transaction(context) as tx:
        recorded = tx.insert(PACKAGE_VERSION, {"package": "shop", "version": version, "checksum": "0" * 64})
        entry = tx.insert(
            CATALOG_ENTRY,
            {"kind": "flow", "name": name, "package": "shop", "package_version_id": recorded["id"], "is_in_code": True},
        )
        if slices is not None:
            definition = {"slices": [{"values": {"store": each}} for each in slices]}
            tx.insert(
                CATALOG_DEFINITION,
                {
                    "package_version_id": recorded["id"],
                    "entry_id": entry["id"],
                    "name": name,
                    "definition": Jsonb(definition),
                },
            )
    return UUID(str(entry["id"]))


@pytest.fixture
def site(empty_database_url: str) -> Site:
    url = empty_database_url
    upgrade(url, SystemClock())
    store = Store(OneConnectionEach(url, "fcon-test"), SystemClock(), new_id)
    context = Context(tenant_id=request_tenant(), actor="system:test", request_id="test-setup")
    admin = Caller(context, Role.ADMINISTRATOR)
    add_user(store, admin, NewUser("ann", PASSWORD))
    add_user(store, admin, NewUser("olive", PASSWORD, Role.OPERATOR))
    add_user(store, admin, NewUser("vera", PASSWORD, Role.VIEWER))
    _force(url, "UPDATE fcon.user SET must_choose_password = false")
    flow_id = _flow(store, context, FLOW, "1.0")
    _flow(store, context, SLICED, "1.1", ["store-01", "store-02"])
    with store.transaction(context) as tx:
        run_id = add_run(tx, NewRun(flow_id, "hand", start_key="a"))
        day_run_id = add_run(tx, NewRun(flow_id, "day", day=date(2026, 12, 14), time_zone="UTC"))
        assert run_id is not None and day_run_id is not None
        add_task(tx, NewTask("plan", flow_id, "1.0", run_id=run_id))
        deliver_id = add_task(tx, NewTask("deliver", flow_id, "1.0", run_id=run_id, delivery_id=a_delivery(tx)))
        assert deliver_id is not None
    _force(url, "UPDATE fcon.run SET state = 'running' WHERE id = %s", run_id)
    _force(url, "UPDATE fcon.task SET state = 'failed' WHERE id = %s", deliver_id)
    return Site(url, run_id, deliver_id, day_run_id)


@contextmanager
def signed_in(site: Site, name: str, *, protected: bool = False) -> Generator[TestClient]:
    """A client of the whole app signed in as `name`; it does not follow redirects."""
    app = create_app(site.url, keys=KEYS, secure_cookies=False, pool_size=1, protected=protected)
    with TestClient(app, follow_redirects=False) as client:
        form = BeautifulSoup(client.get("/sign-in").text, "html.parser")
        token = form.find("input", attrs={"name": "sign_in_token"})
        assert isinstance(token, Tag)
        client.post("/sign-in", data={"username": name, "password": PASSWORD, "sign_in_token": token["value"]})
        yield client


@pytest.fixture
def operator(site: Site) -> Generator[TestClient]:
    with signed_in(site, "olive") as client:
        yield client


@pytest.fixture
def viewer(site: Site) -> Generator[TestClient]:
    with signed_in(site, "vera") as client:
        yield client


def page(client: TestClient, path: str) -> BeautifulSoup:
    answer = client.get(path)
    assert answer.status_code == 200, (path, answer.status_code)
    return BeautifulSoup(answer.text, "html.parser")


def words(shown: Tag, selector: str) -> list[str]:
    return [" ".join(each.get_text(" ", strip=True).split()) for each in shown.select(selector)]


def form_of(shown: BeautifulSoup, button: str) -> Tag:
    """The one form whose button says `button`."""
    found = [form for form in shown.select("form") if button in words(form, "button")]
    assert len(found) == 1, (button, len(found))
    return found[0]


def press(client: TestClient, path: str, button: str, **typed: str) -> tuple[int, str, BeautifulSoup]:
    """Opens the page at `path` and sends the form of `button` as the page holds it, with the fields `typed`."""
    form = form_of(page(client, path), button)
    fields = {str(each["name"]): str(each.get("value", "")) for each in form.select("input")}
    answer = client.post(str(form["action"]), data={**fields, **typed})
    return answer.status_code, answer.headers.get("location", ""), BeautifulSoup(answer.text, "html.parser")


def run_path(run_id: UUID) -> str:
    return f"/runs/{run_id}"


def task_path(site: Site) -> str:
    return f"/runs/{site.run_id}/tasks/{site.deliver_id}"


def state(client: TestClient, path: str) -> list[str]:
    return words(page(client, path), ".run-state .badge")


# -- Run now --------------------------------------------------------------------------------------


def test_the_runs_of_one_flow_have_run_now_for_an_operator(operator: TestClient):
    assert words(form_of(page(operator, f"/runs?flow={FLOW}"), "Run now"), "button") == ["Run now"]


def test_the_runs_of_every_flow_have_no_run_now(operator: TestClient):
    assert "Run now" not in words(page(operator, "/runs"), "button")


def test_run_now_leads_to_the_new_run_queued_by_hand(operator: TestClient, site: Site):
    status, location, _ = press(operator, f"/runs?flow={FLOW}", "Run now")

    assert status == 303
    assert location.startswith("/runs/") and location != run_path(site.run_id)
    assert state(operator, location) == ["queued"]


def test_run_now_of_a_flow_over_a_table_leads_to_its_runs(operator: TestClient):
    status, location, _ = press(operator, f"/runs?flow={SLICED}", "Run now")

    assert (status, location) == (303, f"/runs?flow={SLICED}")
    assert words(page(operator, location), "#runs tbody td:nth-child(3)") == ["hand", "hand"]


def test_run_now_of_a_flow_not_in_the_code_says_so(operator: TestClient):
    status, _, shown = press(operator, f"/runs?flow={FLOW}", "Run now", flow="shop.gone")

    assert status == 400
    assert words(shown, "[role=alert]") == ["No flow shop.gone is in the code: pick one from the runs' list of flows."]


# -- Cancel run -----------------------------------------------------------------------------------


def test_cancel_run_leads_back_to_the_run_cancelled(operator: TestClient, site: Site):
    status, location, _ = press(operator, run_path(site.run_id), "Cancel run")

    assert (status, location) == (303, run_path(site.run_id))
    assert state(operator, location) == ["cancelled"]


def test_an_ended_run_has_no_cancel_run(operator: TestClient, site: Site):
    press(operator, run_path(site.run_id), "Cancel run")

    assert "Cancel run" not in words(page(operator, run_path(site.run_id)), "button")


def test_a_day_s_run_has_no_cancel_run(operator: TestClient, site: Site):
    assert "Cancel run" not in words(page(operator, run_path(site.day_run_id)), "button")


def test_a_cancel_of_a_run_changed_since_it_was_read_is_refused(operator: TestClient, site: Site):
    form = form_of(page(operator, run_path(site.run_id)), "Cancel run")
    fields = {str(each["name"]): str(each.get("value", "")) for each in form.select("input")}
    operator.post(str(form["action"]), data=fields)

    answer = operator.post(str(form["action"]), data=fields)

    assert answer.status_code == 409
    alert = words(BeautifulSoup(answer.text, "html.parser"), "[role=alert]")
    assert alert == ["Someone else changed the run since it was read: here it is as it is now."]


def test_a_cancel_the_engine_refuses_says_why(operator: TestClient, site: Site):
    form = form_of(page(operator, run_path(site.run_id)), "Cancel run")
    token = form.select_one(f"input[name={FORM_TOKEN_FIELD}]")
    assert token is not None

    answer = operator.post(
        f"{run_path(site.day_run_id)}/cancel", data={FORM_TOKEN_FIELD: str(token["value"]), "version": "1"}
    )

    assert answer.status_code == 409
    alert = words(BeautifulSoup(answer.text, "html.parser"), "[role=alert]")
    assert alert == ["A day's run is never cancelled: switching its flow off ends its stream."]


def test_a_cancel_of_a_run_the_tenant_has_not_is_not_found(operator: TestClient, site: Site):
    form = form_of(page(operator, run_path(site.run_id)), "Cancel run")
    fields = {str(each["name"]): str(each.get("value", "")) for each in form.select("input")}

    assert operator.post(f"/runs/{new_id()}/cancel", data=fields).status_code == 404


# -- a protected environment ------------------------------------------------------------------------


def test_in_a_protected_environment_a_cancel_needs_a_reason(site: Site):
    with signed_in(site, "olive", protected=True) as client:
        status, _, shown = press(client, run_path(site.run_id), "Cancel run")

        assert status == 400
        assert "reason" in " ".join(words(shown, "[role=alert]"))
        assert state(client, run_path(site.run_id)) == ["running"]


def test_in_a_protected_environment_a_cancel_with_a_reason_is_made(site: Site):
    with signed_in(site, "olive", protected=True) as client:
        assert words(form_of(page(client, run_path(site.run_id)), "Cancel run"), "label") == ["Reason"]

        status, _, _ = press(client, run_path(site.run_id), "Cancel run", reason="the supplier is down")

        assert status == 303
        assert state(client, run_path(site.run_id)) == ["cancelled"]


def test_in_a_protected_environment_run_now_needs_a_reason(site: Site):
    with signed_in(site, "olive", protected=True) as client:
        status, _, shown = press(client, f"/runs?flow={FLOW}", "Run now")

        assert status == 400
        assert "reason" in " ".join(words(shown, "[role=alert]"))


def test_elsewhere_a_form_has_no_reason_field(operator: TestClient, site: Site):
    assert words(form_of(page(operator, run_path(site.run_id)), "Cancel run"), "label") == []


# -- Retry -------------------------------------------------------------------------------------------


def test_retry_leads_back_to_the_task_queued(operator: TestClient, site: Site):
    status, location, _ = press(operator, task_path(site), "Retry")

    assert (status, location) == (303, task_path(site))
    assert state(operator, location) == ["queued"]


def test_a_retry_of_a_task_changed_since_it_was_read_is_refused(operator: TestClient, site: Site):
    form = form_of(page(operator, task_path(site)), "Retry")
    fields = {str(each["name"]): str(each.get("value", "")) for each in form.select("input")}
    operator.post(str(form["action"]), data=fields)

    answer = operator.post(str(form["action"]), data=fields)

    assert answer.status_code == 409
    alert = words(BeautifulSoup(answer.text, "html.parser"), "[role=alert]")
    assert alert == ["Someone else changed the task since it was read: here it is as it is now."]


def test_a_retry_of_a_task_whose_version_is_no_longer_installed_says_what_to_do(operator: TestClient, site: Site):
    """Shop 1.0 is published in the registry and installed no more: its task is not retried there."""
    store = Store(OneConnectionEach(site.url, "fcon-test"), SystemClock(), new_id)
    a_version(store, Context(tenant_id=request_tenant(), actor="system:test", request_id="test"), "1.0", package="shop")

    status, _, shown = press(operator, task_path(site), "Retry")

    assert status == 409
    [alert] = words(shown, "[role=alert]")
    assert alert.startswith("Shop 1.0 is no longer installed. Run it on the switched-on version")
    assert state(operator, task_path(site)) == ["failed"]


def test_a_task_a_retry_cannot_requeue_has_no_retry(operator: TestClient, site: Site):
    press(operator, task_path(site), "Retry")

    assert "Retry" not in words(page(operator, task_path(site)), "button")


def test_a_retry_of_a_task_of_another_run_is_not_found(operator: TestClient, site: Site):
    form = form_of(page(operator, task_path(site)), "Retry")
    fields = {str(each["name"]): str(each.get("value", "")) for each in form.select("input")}

    answer = operator.post(f"/runs/{site.day_run_id}/tasks/{site.deliver_id}/retry", data=fields)

    assert answer.status_code == 404


# -- a viewer ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("path", [f"/runs?flow={FLOW}", "run", "task"])
def test_a_viewer_sees_no_action(viewer: TestClient, site: Site, path: str):
    address = {"run": run_path(site.run_id), "task": task_path(site)}.get(path, path)

    assert page(viewer, address).select("main.page form[method=post]") == []


def test_a_viewer_s_cancel_is_refused(viewer: TestClient, site: Site):
    token = page(viewer, run_path(site.run_id)).select_one(f"input[name={FORM_TOKEN_FIELD}]")
    assert token is not None

    answer = viewer.post(
        f"{run_path(site.run_id)}/cancel", data={FORM_TOKEN_FIELD: str(token["value"]), "version": "1"}
    )

    assert answer.status_code == 403
    assert state(viewer, run_path(site.run_id)) == ["running"]
