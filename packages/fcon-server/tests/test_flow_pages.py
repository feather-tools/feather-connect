"""The Flows pages through the whole app, signed in (packages-flows-workers-pages, design decisions 1 and 2).

The flows and a flow's settings with their sources for an operator, refused for a viewer; the
switch, from the list and from the flow's page, the schedule and its time zone, set and cleared,
each answered with a redirect back or with the page and the refusal's text; nothing done twice
for a second press, and nothing of another person's overwritten.
"""

from collections.abc import Iterator
from uuid import UUID

import psycopg
import pytest
from fastapi.testclient import TestClient
from install_kit import a_version
from pages_kit import Site, a_site, alert_of, fact, form_of, page, press, row, signed_in, soup, words
from switch_kit import STOCK, WAITING, definitions_of, installed, switched_on

from fcon_server.catalog.definitions import read_definitions
from fcon_server.catalog.operator_settings import set_setting
from fcon_server.catalog.recording import record
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.users.rights import Role

pytestmark = pytest.mark.database

DAILY, SALES = "shop-flows.daily", "shop-flows.sales"
FLOW = f"/flows/{DAILY}"
EDIT = f"{FLOW}?edit=schedule"
CHANGED = "Someone else changed the flow since it was read: here it is as it is now."


@pytest.fixture
def site(empty_database_url: str) -> Site:
    """shop-flows 1.0: `daily`, every 15 minutes in the code, and `sales`, over a table of two stores; a dataset, a route."""
    site = a_site(empty_database_url)
    stores = [{"values": {"store": "store-01"}, "schedule": "5 * * * *"}, {"values": {"store": "store-02"}}]
    data = {
        "package": "shop-flows",
        "version": "1.0",
        "flows": [
            {"name": DAILY, "settings": {"schedule": "every 15m"}},
            {"name": SALES, "slices": stores, "settings": {"schedule": "0 6 * * *", "time-zone": "Europe/Paris"}},
        ],
        "datasets": [{"name": "shop-flows.orders", "key": ["id"]}],
        "routes": [{"name": "shop-flows.to-till", "dataset": "shop-flows.orders"}],
    }
    record(site.store, site.as_role(Role.DEVELOPER), read_definitions(data))
    return site


@pytest.fixture
def client(site: Site) -> Iterator[TestClient]:
    """olive, an operator, signed in."""
    with signed_in(site) as client:
        yield client


def set_by_another(site: Site, setting: str, value: str) -> None:
    set_setting(site.store, site.as_role(Role.OPERATOR), DAILY, setting, value, protected=False)


def writes(site: Site) -> int:
    return len([each for each in site.audited("fcon.operator_setting") if each[1] != "refused"])


# -- the flows ---------------------------------------------------------------------------------


def test_the_flows_show_their_switch_schedule_and_last_run(site: Site, client: TestClient):
    shown = page(client, "/flows")

    assert row(shown, DAILY) == [
        DAILY,
        "shop-flows 1.0",
        "off",
        "every 15m",
        "code",
        "never run",
        f"Switch on {DAILY}",
    ]
    assert row(shown, SALES)[3:5] == ["one per row of its table Europe/Paris", "code"]
    assert words(shown, ".sidebar [aria-current=page]") == ["Flows"]


def test_a_flow_s_last_run_leads_to_it(site: Site, client: TestClient):
    with psycopg.connect(site.url) as connection:
        found = connection.execute("SELECT id FROM fcon.catalog_entry WHERE name = %s", [DAILY]).fetchone()
    assert found is not None and isinstance(found[0], UUID)
    with site.store.transaction(site.context) as tx:
        run_id = add_run(tx, NewRun(found[0], "hand", start_key="a"))

    listed, shown = page(client, "/flows"), page(client, FLOW)

    assert row(listed, DAILY)[5].endswith("UTC queued")
    assert fact(shown, "Last run").endswith("UTC queued")
    assert [link["href"] for link in shown.select(".facts a")] == [
        f"/runs/{run_id}",
        f"/runs?flow={DAILY}",
    ]


def test_a_flow_s_package_leads_to_its_page_once_it_is_published(site: Site, client: TestClient):
    """Definitions may be recorded without publishing the package; it has no page then."""
    before = [page(client, path).select("a[href='/packages/shop-flows']") for path in ("/flows", FLOW)]
    a_version(site.store, site.context, "1.0")

    after = [len(page(client, path).select("a[href='/packages/shop-flows']")) for path in ("/flows", FLOW)]

    assert (before, after) == ([[], []], [2, 1])


def test_with_no_flow_the_page_says_so(empty_database_url: str):
    with signed_in(a_site(empty_database_url)) as client:
        assert "No flow yet." in words(page(client, "/flows"), "main p")[0]


@pytest.mark.parametrize("path", ["/flows", FLOW], ids=["list", "flow"])
def test_a_viewer_is_refused_the_pages(site: Site, path: str):
    with signed_in(site, "vera") as viewer:
        answer = viewer.get(path)

    assert answer.status_code == 403
    assert DAILY not in answer.text


@pytest.mark.parametrize(
    ("path", "fields"),
    [(f"{FLOW}/switch", {"to": "on"}), (f"{FLOW}/settings/schedule", {"change": "set", "value": "every 1h"})],
    ids=["switch", "schedule"],
)
def test_a_viewer_s_change_is_refused_and_audited(site: Site, path: str, fields: dict[str, str]):
    with signed_in(site, "vera") as viewer:
        token = page(viewer, "/").select_one("input[name=csrf_token]")
        assert token is not None

        answer = viewer.post(path, data={"csrf_token": str(token["value"]), "version": "0", **fields})

    assert (answer.status_code, writes(site)) == (403, 0)
    assert site.audited("fcon.tenant")[-1][1:] == ("refused", "not allowed to change settings")


@pytest.mark.parametrize("name", ["shop-flows.nope", "nobody", "%00", "shop%00flows.daily"])
def test_a_flow_the_code_does_not_declare_is_not_found(client: TestClient, name: str):
    assert client.get(f"/flows/{name}").status_code == 404


# -- the switch --------------------------------------------------------------------------------


def test_a_flow_is_switched_on_in_the_list_and_off_on_its_page(site: Site, client: TestClient):
    answer = press(client, page(client, "/flows"), f"Switch on {DAILY}")

    assert (answer.status_code, answer.headers["location"]) == (303, f"/flows?changed={DAILY}")
    listed = page(client, answer.headers["location"])
    assert (words(listed, ".notice"), row(listed, DAILY)[2]) == ([f"{DAILY} is switched on."], "on")

    answer = press(client, page(client, FLOW), f"Switch off {DAILY}")

    assert (answer.status_code, answer.headers["location"]) == (303, f"{FLOW}?changed=on")
    shown = page(client, answer.headers["location"])
    assert (words(shown, ".notice"), fact(shown, "Switch")) == ([f"{DAILY} is switched off."], "off")
    assert fact(shown, "Set by").startswith("operator: olive, 20")


def test_a_switch_pressed_twice_is_made_once(site: Site, client: TestClient):
    shown = page(client, "/flows")

    answers = [press(client, shown, f"Switch on {DAILY}").status_code for _ in range(2)]

    assert (answers, writes(site)) == ([303, 303], 1)


@pytest.mark.parametrize("path", ["/flows", FLOW], ids=["list", "flow"])
def test_a_switch_changed_since_it_was_read_is_refused(site: Site, client: TestClient, path: str):
    shown = page(client, path)
    set_by_another(site, "on", "on")
    set_by_another(site, "on", "off")

    answer = press(client, shown, f"Switch on {DAILY}")

    assert alert_of(answer) == (409, CHANGED)
    assert words(soup(answer.text), "h1") == [("Flows" if path == "/flows" else DAILY)]


def test_a_flow_waiting_for_one_that_is_off_is_refused_naming_both(empty_database_url: str):
    site = a_site(empty_database_url)
    stock = definitions_of("2.0", package="stock-flows", flows=STOCK)
    installed(site.store, site.context, "2.0", stock, package="stock-flows")
    switched_on(site.store, site.context, "2.0", package="stock-flows")
    installed(site.store, site.context, "1.2", definitions_of("1.2", flows=WAITING))
    switched_on(site.store, site.context, "1.2")

    with signed_in(site) as client:
        answer = press(client, page(client, "/flows"), "Switch on shop-flows.orders-sync")

    assert alert_of(answer) == (
        409,
        "shop-flows.orders-sync waits for the data of stock-flows.stock-feed, which is off.",
    )


def test_a_switch_to_neither_on_nor_off_is_refused(site: Site, client: TestClient):
    token = form_of(page(client, FLOW), f"Switch on {DAILY}").select_one("input[name=csrf_token]")
    assert token is not None

    answer = client.post(f"{FLOW}/switch", data={"csrf_token": str(token["value"]), "version": "0", "to": "maybe"})

    assert (answer.status_code, writes(site)) == (422, 0)


@pytest.mark.parametrize("name", ["shop-flows.orders", "shop-flows.to-till", "%00"], ids=["dataset", "route", "nul"])
@pytest.mark.parametrize(
    ("path", "fields"),
    [("switch", {"to": "off"}), ("settings/schedule", {"change": "set", "value": "every 1h"})],
    ids=["switch", "schedule"],
)
def test_what_is_no_flow_is_not_found_and_not_changed(
    site: Site, client: TestClient, name: str, path: str, fields: dict[str, str]
):
    token = form_of(page(client, FLOW), f"Switch on {DAILY}").select_one("input[name=csrf_token]")
    assert token is not None

    answer = client.post(f"/flows/{name}/{path}", data={"csrf_token": str(token["value"]), "version": "0", **fields})

    assert (answer.status_code, writes(site)) == (404, 0)


# -- the settings ------------------------------------------------------------------------------


def test_a_flow_s_settings_show_their_values_and_sources(site: Site, client: TestClient):
    shown = page(client, FLOW)

    assert row(shown, "schedule") == ["schedule", "every 15m", "code", "Edit schedule"]
    assert row(shown, "time-zone") == ["time-zone", "UTC", "default", "Edit time-zone"]
    assert row(shown, "tries")[3] == ""
    assert "on" not in words(shown, "tbody th")


def test_each_row_of_a_table_shows_its_schedule(client: TestClient):
    shown = page(client, f"/flows/{SALES}")

    assert row(shown, "schedule (store-01)") == ["schedule (store-01)", "5 * * * *", "code", ""]
    assert row(shown, "schedule (store-02)")[1] == "0 6 * * *"


def test_an_operator_s_schedule_for_every_row_says_what_it_stands_over(site: Site, client: TestClient):
    edit = page(client, f"/flows/{SALES}?edit=schedule")
    assert words(edit, "#edit-hint")[0].endswith("It takes the place of each row's own.")

    press(client, edit, "Save", value="every 1h")

    shown = page(client, f"/flows/{SALES}")
    assert row(shown, "schedule (store-01)")[1] == "every 1h The code's own: 5 * * * *"
    assert row(shown, "schedule (store-02)")[1] == "every 1h"


def test_a_schedule_is_set_then_the_code_s_used_again(site: Site, client: TestClient):
    shown = page(client, EDIT)
    assert words(shown, "#edit-hint") == [
        "Five cron fields, such as 0 6 * * *, or an interval of a minute or more, such as every 15m, or none."
    ]

    answer = press(client, shown, "Save", value="every 1h")

    assert (answer.status_code, answer.headers["location"]) == (303, f"{FLOW}?changed=schedule")
    shown = page(client, answer.headers["location"])
    assert words(shown, ".notice") == ["Saved the change to schedule."]
    value, source = row(shown, "schedule")[1:3]
    assert value == "every 1h The code's own: every 15m"
    assert source.startswith("operator: olive, 20")
    assert row(page(client, "/flows"), DAILY)[3:5] == ["every 1h", "operator"]

    assert press(client, shown, "Use the code's value for schedule").status_code == 303
    assert row(page(client, FLOW), "schedule")[1:3] == ["every 15m", "code"]


def test_a_time_zone_is_set_and_the_default_used_again(site: Site, client: TestClient):
    press(client, page(client, f"{FLOW}?edit=time-zone"), "Save", value="Europe/Paris")

    shown = page(client, FLOW)
    assert row(shown, "time-zone")[1] == "Europe/Paris The default: UTC"
    assert row(page(client, "/flows"), DAILY)[3] == "every 15m Europe/Paris"

    press(client, shown, "Use the default for time-zone")
    assert row(page(client, FLOW), "time-zone")[1:3] == ["UTC", "default"]


def test_a_value_that_is_no_schedule_is_refused_and_kept_to_correct(site: Site, client: TestClient):
    answer = press(client, page(client, EDIT), "Save", value="every morning")

    status, alert = alert_of(answer)
    assert (status, writes(site)) == (400, 0)
    assert alert == (
        "'every morning' is not a schedule. A schedule is five cron fields, such as 0 6 * * *,"
        " or an interval of a minute or more, such as every 15m, or none."
    )
    field = soup(answer.text).select_one("#edit-value")
    assert field is not None and field["value"] == "every morning"


def test_a_schedule_changed_since_it_was_read_is_refused(site: Site, client: TestClient):
    shown = page(client, EDIT)
    set_by_another(site, "schedule", "every 2h")

    answer = press(client, shown, "Save", value="every 1h")

    assert alert_of(answer) == (409, CHANGED.replace("flow", "schedule"))
    after = soup(answer.text)
    assert row(after, "schedule")[1] == "every 2h The code's own: every 15m"
    assert after.select_one("#edit-value") is None


def test_a_value_cleared_twice_is_cleared_once(site: Site, client: TestClient):
    set_by_another(site, "schedule", "every 2h")
    shown = page(client, FLOW)

    answers = [press(client, shown, "Use the code's value for schedule").status_code for _ in range(2)]

    assert (answers, writes(site)) == ([303, 303], 2)


def test_a_setting_not_changed_here_is_not_found(site: Site, client: TestClient):
    token = form_of(page(client, FLOW), f"Switch on {DAILY}").select_one("input[name=csrf_token]")
    assert token is not None

    sent = {"csrf_token": str(token["value"]), "version": "0", "change": "set", "value": "3"}
    answer = client.post(f"{FLOW}/settings/tries", data=sent)

    assert (answer.status_code, writes(site)) == (404, 0)


def test_what_the_address_says_was_changed_is_not_repeated(client: TestClient):
    assert words(page(client, f"{FLOW}?changed=anything"), ".notice") == []
    assert words(page(client, "/flows?changed=anything"), ".notice") == []


# -- a protected environment -------------------------------------------------------------------


def test_a_protected_environment_asks_why_on_the_flow_s_page(site: Site):
    with signed_in(site, protected=True) as client:
        listed = page(client, "/flows")
        assert words(listed, "tbody button") == []
        [link] = [each for each in listed.select(".row-actions a") if DAILY in each.get_text()]
        shown = page(client, str(link["href"]))

        refused = press(client, shown, f"Switch on {DAILY}")
        assert alert_of(refused)[0] == 400
        assert "a protected environment needs a reason for every change" in alert_of(refused)[1]
        assert press(client, shown, f"Switch on {DAILY}", reason="stock is ready").status_code == 303

        edit = page(client, EDIT)
        assert press(client, edit, "Save", value="every 1h").status_code == 400
        assert press(client, edit, "Save", value="every 1h", reason="less load").status_code == 303
        cleared = press(client, page(client, FLOW), "Use the code's value for schedule")
        assert alert_of(cleared)[0] == 400

    changes = [each for each in site.audited("fcon.operator_setting") if each[1] != "refused"]
    assert [each[2] for each in changes] == ["stock is ready", "less load"]
