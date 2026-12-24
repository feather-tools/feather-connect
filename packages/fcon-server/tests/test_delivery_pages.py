"""A delivery's page through the whole app, signed in (dashboard-pages, #174).

Its counts, attempts and the destination's answers for an operator, refused for a viewer; the
answers paged and narrowed; Retry of a failed one, with the refusals; what was sent never shown.
"""

from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest
from delivery_kit import UNKNOWN, answer, fail
from fastapi.testclient import TestClient
from pages_kit import Site, a_site, alert_of, fact, form_of, page, press, row, signed_in, text_of, words
from server_kit import Ledger, a_catalog, an_order

from fcon_server.delivery import listing, operating
from fcon_server.store.transaction import Transaction

pytestmark = pytest.mark.database


@pytest.fixture
def site(empty_database_url: str) -> Site:
    return a_site(empty_database_url)


@pytest.fixture
def ledger(site: Site) -> Ledger:
    """A route of a dataset of orders by day, in the pages' tenant."""
    dataset_id, routes = a_catalog(site.store, site.context, {"erp": {}})
    return Ledger(site.store, site.context, dataset_id, routes["erp"])


@pytest.fixture
def client(site: Site) -> Iterator[TestClient]:
    """olive, an operator, signed in."""
    with signed_in(site) as client:
        yield client


def given_up(ledger: Ledger) -> UUID:
    """A delivery that failed, its task too, as a worker leaves both."""
    delivery_id = ledger.seal(an_order(1001))
    fail(ledger, delivery_id, "no answer")

    def end(tx: Transaction) -> None:
        tx.execute(
            "UPDATE fcon.task SET state = 'failed' WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s",
            {"id": delivery_id},
        )

    ledger.run(end)
    return delivery_id


def test_a_delivery_shows_its_counts_attempts_and_answers_and_not_what_was_sent(ledger: Ledger, client: TestClient):
    delivery_id = ledger.seal(an_order(1001, amount="77.77"), {**an_order(1), "order_id": "<b>2</b>"})
    answer(ledger, delivery_id, "<b>2</b>", reason=f"{UNKNOWN} <i>")
    name = ledger.run(lambda tx: listing.route_name(tx, ledger.route_id))

    shown = page(client, f"/deliveries/{delivery_id}")

    assert (fact(shown, "State"), fact(shown, "Route"), fact(shown, "Kind")) == ("applied", name, "live")
    assert (fact(shown, "Applied"), fact(shown, "Refused"), fact(shown, "Set aside")) == ("1", "1", "1")
    slice_page = f"/data/{name.split('.')[0]}.orders/slices/"
    links = [str(each["href"]) for each in shown.select(".facts a")]
    assert links[0] == f"/routes/{name}" and links[1].startswith(slice_page)
    assert links[2] == f"{links[1]}/compare?from=0&to=1"
    [attempt] = shown.select(".attempts tbody tr")
    assert [text_of(each) for each in attempt.select("th, td")][3] == "succeeded"
    assert row(shown, "1001") == ["1001", "written", "applied", "W-1001", ""]
    assert row(shown, "<b>2</b>") == ["<b>2</b>", "written", "refused", "", f"{UNKNOWN} <i>"]
    assert "77.77" not in str(shown) and "not shown" in words(shown, "main > p.detail")[0]
    assert shown.select("main .actions") == []


def test_the_answers_are_narrowed_and_paged(ledger: Ledger, client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("fcon_server.delivery.one_delivery.ANSWERS_PAGE", 2)
    delivery_id = ledger.seal(*[an_order(number) for number in range(1001, 1006)])
    answer(ledger, delivery_id, "1004")
    path = f"/deliveries/{delivery_id}"

    first = page(client, path)
    second = page(client, str(first.select(".paging a")[0]["href"]))

    assert words(first, ".answers tbody th") == ["1001", "1002"]
    assert words(second, ".answers tbody th") == ["1003", "1004"]
    assert words(second, ".paging a") == ["First answers", "More answers"]
    assert words(page(client, f"{path}?outcome=refused"), ".answers tbody th") == ["1004"]
    of_one = page(client, f"{path}?key=1002&outcome=nonsense")
    assert words(of_one, ".answers tbody th") == ["1002"]
    assert words(page(client, f"{path}?key=9999"), "section p") == ["No answer matches."]
    assert len(page(client, f"{path}?key={'9' * 201}").select(".answers tbody tr")) == 2


def test_a_key_not_found_yet_in_what_was_looked_through_says_so(
    ledger: Ledger, client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    delivery_id = ledger.seal(an_order(1001))
    answer(ledger, delivery_id)
    monkeypatch.setattr("fcon_server.delivery.one_delivery.BLOCKS_READ", 0)

    shown = page(client, f"/deliveries/{delivery_id}?key=1001")

    assert words(shown, "section p") == ["None so far: there are more answers to look through.", "More answers"]


def test_a_delivery_not_tried_yet_says_so_and_what_it_waits_behind(ledger: Ledger, client: TestClient):
    first = given_up(ledger)
    second = ledger.seal(an_order(1001, amount="12.00"))

    shown = page(client, f"/deliveries/{second}")

    assert words(shown, "section p") == ["Not tried yet.", "No answer yet, or its answers are no longer kept."]
    assert fact(shown, "Waits behind") == "version 1"
    assert shown.select_one(f".facts a[href='/deliveries/{first}']") is not None


def test_a_delivery_that_sends_a_state_shows_no_version(ledger: Ledger, client: TestClient):
    first = given_up(ledger)
    ledger.run(lambda tx: operating.skip(tx, first, "not needed"))
    [second] = [each for each in ledger.deliveries() if each != first]

    shown = page(client, f"/deliveries/{second}")

    assert fact(shown, "Kind") == "catch up"
    assert fact(shown, "State").startswith("waiting after skipping ")
    assert "Version" not in words(shown, ".facts dt")


def test_a_failed_delivery_is_retried_once(ledger: Ledger, client: TestClient, site: Site):
    path = f"/deliveries/{given_up(ledger)}"
    read = page(client, path)

    first, second = press(client, read, "Retry"), press(client, read, "Retry")

    assert fact(read, "State") == "failed no answer"
    assert (first.status_code, first.headers["location"]) == (303, path)
    assert fact(page(client, path), "State") == "failed A worker will try it again."
    assert (page(client, path).select("main .actions"), second.status_code) == ([], 409)
    assert "changed the delivery since it was read" in alert_of(second)[1]


def test_a_retry_of_another_task_is_refused(ledger: Ledger, client: TestClient):
    path = f"/deliveries/{given_up(ledger)}"

    answered = press(client, page(client, path), "Retry", task=str(uuid4()))

    assert answered.status_code == 409


def test_a_protected_environment_asks_why_a_delivery_is_retried(ledger: Ledger, site: Site):
    path = f"/deliveries/{given_up(ledger)}"
    with signed_in(site, protected=True) as client:
        refused = press(client, page(client, path), "Retry")
        done = press(client, page(client, path), "Retry", reason="the ERP is back")

    assert (refused.status_code, done.status_code) == (400, 303)
    assert site.audited("fcon.task")[-1][1:] == ("update", "the ERP is back")


def test_a_viewer_is_refused_the_page_and_the_retry(ledger: Ledger, client: TestClient, site: Site):
    path = f"/deliveries/{given_up(ledger)}"
    form = form_of(page(client, path), "Retry")
    sent = {str(each["name"]): str(each["value"]) for each in form.select("input")}
    with signed_in(site, "vera") as viewer:
        token = page(viewer, "/").select_one("input[name=csrf_token]")
        assert token is not None
        seen, pressed = viewer.get(path), viewer.post(f"{path}/retry", data=sent | {"csrf_token": str(token["value"])})

    assert (seen.status_code, pressed.status_code) == (403, 403)
    assert "1001" not in seen.text
    assert site.audited("fcon.tenant")[-1][1] == "refused"


def test_a_delivery_that_is_not_there_is_not_found(ledger: Ledger, client: TestClient):
    path = f"/deliveries/{given_up(ledger)}"
    form = form_of(page(client, path), "Retry")
    sent = {str(each["name"]): str(each["value"]) for each in form.select("input")}

    for gone in (f"/deliveries/{uuid4()}", "/deliveries/not-an-id"):
        assert client.get(gone).status_code == 404
        assert client.post(f"{gone}/retry", data=sent).status_code == 404
