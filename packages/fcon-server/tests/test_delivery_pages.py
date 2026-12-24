"""A delivery's page through the whole app, signed in (dashboard-pages, #174).

Its counts, attempts and the destination's answers for an operator, refused for a viewer; the
answers paged and narrowed; Retry of a failed one, with the refusals; what was sent, its values only for one who may see personal data.
"""

from collections.abc import Iterator
from uuid import UUID, uuid4

import psycopg
import pytest
from bs4 import BeautifulSoup
from data_kit import name_of
from delivery_kit import UNKNOWN, answer, fail
from fastapi.testclient import TestClient
from gate_kit import Shop, approve, deliver, new_route
from pages_kit import Site, a_site, alert_of, fact, form_of, page, press, row, signed_in, soup, text_of, words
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


def test_a_delivery_shows_its_counts_attempts_and_answers(ledger: Ledger, client: TestClient):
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
    assert shown.select("main .actions") == []


def test_what_waits_for_approval_is_counted_as_it_is_now(client: TestClient, site: Site):
    """Every order waits, so no block of the delivery has an answer; once approved, none of them waits."""
    orders, shop = new_route(site.store, site.context)({"approval": "every-record"}), Shop()
    delivery_id = deliver(orders, shop, an_order(1001), an_order(1002))
    route, dataset = name_of(orders, orders.route_id), name_of(orders)

    before = page(client, f"/deliveries/{delivery_id}")
    listed = page(client, f"/routes/{route}")
    record = page(client, f"/data/{dataset}/record?key=1001")
    approve(orders)
    after = page(client, f"/deliveries/{delivery_id}")
    listed_after = page(client, f"/routes/{route}")

    assert (fact(before, "Waiting for approval"), row(record, route)[3]) == ("2", "waits for approval")
    assert fact(after, "Waiting for approval") == "0"
    assert [waiting_in(each, delivery_id) for each in (listed, listed_after)] == ["2", "0"]


def waiting_in(shown: BeautifulSoup, delivery_id: UUID) -> str:
    """How many changes of the delivery its line in the route's list says wait."""
    [line] = [each for each in shown.select("tbody tr") if each.select(f"a[href='/deliveries/{delivery_id}']")]
    heads = [text_of(each) for each in shown.select(".deliveries thead th")]
    return text_of(line.select("th, td")[heads.index("Waiting")])


@pytest.fixture
def looker(site: Site) -> Iterator[TestClient]:
    """olive, signed in, who may see personal data."""
    with psycopg.connect(site.url) as connection:
        connection.execute("UPDATE fcon.user SET is_personal_data_reader = true WHERE name = 'olive'")
    with signed_in(site) as client:
        yield client


def two_deliveries(ledger: Ledger) -> UUID:
    """Order 1001 at 100.00, then at 110.00 with a new order beside it, which was refused; gives the second delivery."""
    ledger.apply(ledger.seal(an_order(1001, amount="100.00")))
    second = ledger.seal(an_order(1001, amount="110.00"), {**an_order(1), "order_id": "<b>2</b>", "amount": "<i>7</i>"})
    answer(ledger, second, "<b>2</b>")
    return second


def test_what_was_sent_is_shown_beside_what_was_there_before_it(ledger: Ledger, looker: TestClient):
    shown = page(looker, f"/deliveries/{two_deliveries(ledger)}")

    changed, new = shown.select(".changes-list > li")
    assert text_of(changed.select("summary")[0]) == "1001 update amount 100.00 → 110.00, +10%"
    assert text_of(new.select("summary")[0]).startswith("<b>2</b> new ")
    assert "refused: unknown product" in text_of(new.select("summary")[0])
    heads = [text_of(each) for each in changed.select("thead th")]
    assert heads == ["Field", "The source had", "Was sent", "There before"]
    [amount] = [each for each in changed.select("tbody tr") if text_of(each).startswith("amount")]
    assert [text_of(each) for each in amount.select("td")] == ["110.00", "110.00", "100.00"]
    assert "What was there before is what this route had sent last; it was not read." in text_of(changed)
    assert shown.select(".changes-list form, .changes-list button") == []  # nothing to approve
    assert "<i>7</i>" not in str(shown)


def test_one_who_may_not_see_personal_data_sees_keys_and_no_value(ledger: Ledger, client: TestClient):
    answered = client.get(f"/deliveries/{two_deliveries(ledger)}")

    shown = soup(answered.text)
    lines = words(shown, ".changes-list summary")
    assert lines == ["1001 update", "<b>2</b> new refused: unknown product"]
    assert "110.00" not in answered.text and "100.00" not in answered.text and "&lt;i&gt;" not in answered.text
    assert "only to people who may see personal data" in words(shown, "section p")[0]


def test_what_was_sent_long_ago_says_it_is_no_longer_kept(ledger: Ledger, looker: TestClient):
    delivery_id = two_deliveries(ledger)
    forget = "DELETE FROM fcon.delivery_answer WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s"
    ledger.run(lambda tx: tx.execute(forget, {"id": delivery_id}))

    assert words(page(looker, f"/deliveries/{delivery_id}"), "section p")[-1] == "What was sent is no longer kept."


def test_a_delete_shows_what_was_there(ledger: Ledger, looker: TestClient):
    ledger.apply(ledger.seal(an_order(1001, amount="100.00"), an_order(1002)))
    delivery_id = ledger.seal(an_order(1002), slices=[{"day": "2026-10-18"}])
    ledger.apply(delivery_id)

    [line] = page(looker, f"/deliveries/{delivery_id}").select(".changes-list > li")

    assert text_of(line.select("summary")[0]).startswith("1001 delete ")
    assert "amount 100.00" in text_of(line) and "The source no longer had the record." in text_of(line)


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
    assert words(page(client, f"{path}?key=9999"), "section p") == [
        "No answer matches.",
        "No change matches.",
    ]
    assert len(page(client, f"{path}?key={'9' * 201}").select(".answers tbody tr")) == 2


def test_a_key_not_found_yet_in_what_was_looked_through_says_so(
    ledger: Ledger, client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    delivery_id = ledger.seal(an_order(1001))
    answer(ledger, delivery_id)
    monkeypatch.setattr("fcon_server.delivery.one_delivery.BLOCKS_READ", 0)

    shown = page(client, f"/deliveries/{delivery_id}?key=1001")

    assert words(shown, "section p") == ["None so far: there are more answers to look through."] * 2
    assert words(shown, ".paging a") == ["More answers"]


def test_a_delivery_not_tried_yet_says_so_and_what_it_waits_behind(ledger: Ledger, client: TestClient):
    first = given_up(ledger)
    second = ledger.seal(an_order(1001, amount="12.00"))

    shown = page(client, f"/deliveries/{second}")

    assert words(shown, "section p") == [
        "Not tried yet.",
        "No answer yet, or its answers are no longer kept.",
        "Nothing has been sent yet.",
    ]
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
