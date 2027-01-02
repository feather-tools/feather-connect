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
from delivery_kit import UNKNOWN, answer, fail, stick_undo, try_again
from fastapi.testclient import TestClient
from gate_kit import Shop, approve, deliver, new_route, reject, send, waiting_holds
from httpx2 import Response
from pages_kit import Site, a_site, alert_of, fact, form_of, page, press, row, signed_in, soup, text_of, words
from server_kit import Ledger, a_catalog, an_order

from fcon_server.delivery import ledger as states
from fcon_server.delivery import listing, operating, sent_changes
from fcon_server.delivery_views import GIVE_UP_WARNING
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


def let_decide(site: Site) -> None:
    """Gives olive the right to decide holds."""
    with psycopg.connect(site.url) as connection:
        connection.execute("UPDATE fcon.user SET is_hold_approver = true WHERE name = 'olive'")


def test_a_delivery_held_whole_leads_an_approver_to_its_hold(site: Site):
    orders = new_route(site.store, site.context)({"approval": "every-delivery"})
    held = deliver(orders, Shop(), an_order(1001), an_order(1002))
    route = name_of(orders, orders.route_id)
    [hold] = waiting_holds(orders)

    with signed_in(site) as olive:
        unlinked = page(olive, f"/deliveries/{held}")
        let_decide(site)
        shown, listed = page(olive, f"/deliveries/{held}"), page(olive, f"/routes/{route}")
        assert (fact(shown, "Waiting for approval"), fact(shown, "Decided in")) == ("2", "its hold")
        assert [str(each["href"]) for each in shown.select(".facts a[href^='/holds']")] == [f"/holds/{hold}"]
        assert waiting_in(listed, held) == "2"
        assert fact(unlinked, "Waiting for approval") == "2" and "/holds/" not in str(unlinked.main)


def test_a_delivery_with_more_than_one_hold_leads_to_its_routes(site: Site):
    orders = new_route(site.store, site.context)({"approval": "by-group", "approval-group": "order_id"})
    held = deliver(orders, Shop(), an_order(1001), an_order(1002))
    assert len(waiting_holds(orders)) == 2

    let_decide(site)
    with signed_in(site) as approver:
        [link] = page(approver, f"/deliveries/{held}").select(".facts a[href^='/holds']")

    assert (text_of(link), link["href"]) == ("2 holds", f"/holds?route={name_of(orders, orders.route_id)}")


def test_a_rejected_delivery_says_that_nothing_was_or_will_be_sent(client: TestClient, site: Site):
    orders = new_route(site.store, site.context)({"approval": "every-delivery"})
    held = deliver(orders, Shop(), an_order(1001))
    reject(orders)

    said = text_of(page(client, f"/deliveries/{held}"))

    assert "Nothing was sent: an approver rejected the delivery." in said
    assert "No answer: nothing was sent." in said
    assert " yet" not in said


def test_a_skipped_delivery_says_that_nothing_was_sent(ledger: Ledger, client: TestClient):
    delivery_id = ledger.seal(an_order(1001))
    ledger.run(lambda tx: states.move(tx, ledger.read(delivery_id), "skipped", {"reason": "the route was restarted"}))

    said = text_of(page(client, f"/deliveries/{delivery_id}"))

    assert "Nothing was sent: the delivery is skipped." in said and "Never tried." in said


def test_a_skipped_delivery_that_was_tried_may_have_sent_something(ledger: Ledger, client: TestClient):
    """The answer never came, so nobody knows what the destination took of it."""
    delivery_id = ledger.seal(an_order(1001))
    fail(ledger, delivery_id, "timed out: the answer did not come")
    ledger.run(lambda tx: states.move(tx, ledger.read(delivery_id), "skipped", {"reason": "given up"}))

    said = text_of(page(client, f"/deliveries/{delivery_id}"))

    assert "It was tried and no answer was kept, so the destination may have taken some of it." in said
    assert "No answer was kept." in said and "othing was sent" not in said


def test_what_an_approver_let_go_says_that_what_they_were_shown_is_not_kept(site: Site, looker: TestClient):
    orders, shop = new_route(site.store, site.context)({"approval": "every-record"}), Shop()
    deliver(orders, shop, an_order(1001))
    released = approve(orders)
    assert released is not None
    send(orders, shop, orders.started(released))

    assert "A person approved them." in text_of(page(looker, f"/deliveries/{released}"))


def test_what_replacing_a_slice_removed_is_said_and_listed(
    site: Site, looker: TestClient, monkeypatch: pytest.MonkeyPatch
):
    dataset_id, routes = a_catalog(site.store, site.context, {"archive": {"write_mode": "replace_slice"}})
    archive = Ledger(site.store, site.context, dataset_id, routes["archive"])
    archive.apply(archive.seal(an_order(1001), an_order(1002, amount="12.00"), an_order(1003)))
    second = archive.seal(an_order(1001), slices=[{"day": "2026-10-18"}])
    archive.apply(second)

    whole = page(looker, f"/deliveries/{second}")
    monkeypatch.setattr(sent_changes, "LEFT_OUT_SHOWN", 1)
    first = page(looker, f"/deliveries/{second}")
    one = page(looker, f"/deliveries/{second}?key=1003")
    drop = "DELETE FROM fcon.delivery_answer WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s"
    archive.run(lambda tx: tx.execute(drop, {"id": second}))
    gone = page(looker, f"/deliveries/{second}")

    assert "Replacing the slice also removed 2 records the delivery left out." in text_of(whole)
    lines = [text_of(each) for each in whole.select(".left-out summary")]
    assert lines[0].startswith("1002 delete") and "amount 12.00" in lines[0] and len(lines) == 2
    assert "left out; the first of them are here, and a look for a record's key finds any other." in text_of(first)
    assert "removed 1 record the delivery left out." in text_of(one) and "No change matches" not in text_of(one)
    assert "which ones can no longer be told here" in text_of(gone)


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
    assert "What was there before is what this route had sent last; the destination may have held something" in text_of(
        changed
    )
    assert "What was there before" not in text_of(new)  # nothing was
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
    assert ("Retry" not in words(page(client, path), "main .actions button"), second.status_code) == (True, 409)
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


# -- Skip and Supersede (#209, point 12b) ------------------------------------------------------------


def supersede(client: TestClient, shown: BeautifulSoup, by: str, reason: str) -> Response:
    """Sends Supersede as the page has it, by the later delivery `by`, saying `reason`."""
    form = form_of(shown, "Supersede")
    sent = {str(each["name"]): str(each.get("value", "")) for each in form.select("input")}
    return client.post(str(form["action"]), data=sent | {"by": by, "reason": reason})


def test_a_failed_delivery_is_skipped_only_with_a_reason(ledger: Ledger, client: TestClient, site: Site):
    path = f"/deliveries/{given_up(ledger)}"
    read = page(client, path)

    refused, done = press(client, read, "Skip"), press(client, read, "Skip", reason="sent by hand")

    assert alert_of(refused) == (400, "Skipping a delivery needs a reason.")
    assert (done.status_code, done.headers["location"]) == (303, path)
    after = page(client, path)
    assert fact(after, "State") == "skipped sent by hand"
    assert fact(after, "Caught up by") == "a delivery"
    assert ("update", "sent by hand") in [each[1:] for each in site.audited("fcon.delivery")]
    assert "Skip" not in words(after, "main button")


def test_a_failed_delivery_is_superseded_by_a_later_one_it_offers(ledger: Ledger, client: TestClient):
    first = given_up(ledger)
    later = ledger.seal(an_order(1001, amount="12.00"), slices=[{"day": "2026-10-18"}])
    path = f"/deliveries/{first}"
    read = page(client, path)

    offered = [(str(each["value"]), text_of(each)) for each in read.select("#supersede-by option")]
    refused = supersede(client, read, str(later), "")
    done = supersede(client, read, str(later), "the full read holds it")

    assert offered == [(str(later), "version 2, waiting")]
    assert alert_of(refused) == (400, "Superseding a delivery needs a reason.")
    assert done.status_code == 303
    assert fact(page(client, path), "Superseded by") == "version 2"


def test_a_failed_delivery_with_nothing_later_says_none_can_supersede_it(ledger: Ledger, client: TestClient):
    shown = page(client, f"/deliveries/{given_up(ledger)}")

    assert "Supersede" not in words(shown, "main button")
    assert "No later delivery of this slice holds everything, so none can supersede it." in text_of(shown)


def test_a_refusal_of_the_ledger_is_said_and_changes_nothing(ledger: Ledger, client: TestClient):
    first = given_up(ledger)
    later = ledger.seal(an_order(1001, amount="12.00"), slices=[{"day": "2026-10-18"}])
    read = page(client, f"/deliveries/{first}")
    ledger.run(lambda tx: operating.skip(tx, later, "not wanted"))

    answered = supersede(client, read, str(later), "the full read")

    assert answered.status_code == 409
    assert f"Delivery {later} is skipped" in alert_of(answered)[1]


def test_a_waiting_delivery_may_be_skipped_and_an_applied_one_not(ledger: Ledger, client: TestClient):
    waiting = ledger.seal(an_order(1001))
    applied = ledger.seal(an_order(1002, day="2026-10-19"))
    ledger.apply(applied)

    assert words(page(client, f"/deliveries/{waiting}"), "main .actions button") == ["Skip"]
    assert page(client, f"/deliveries/{applied}").select("main .actions") == []


def test_a_delivery_being_tried_again_says_so_and_may_be_skipped_with_a_warning(ledger: Ledger, client: TestClient):
    delivery_id = ledger.seal(an_order(1001))
    try_again(ledger, delivery_id, "timed out")
    path = f"/deliveries/{delivery_id}"
    shown = page(client, path)

    done = press(client, shown, "Skip", reason="sent by hand")

    assert fact(shown, "State").startswith("retrying Retrying: try 1 of 6, last error: timed out, next try at ")
    assert words(shown, "main .actions button") == ["Skip"]
    assert "An earlier try may have sent part of it" in text_of(shown)
    assert done.status_code == 303
    assert fact(page(client, path), "State") == "skipped sent by hand (an earlier try may have sent part of it)"


@pytest.fixture
def stuck(site: Site) -> tuple[Ledger, str]:
    """A delivery whose undo the destination refused for good, its task failed, as a worker leaves it; and its page."""
    dataset_id, routes = a_catalog(site.store, site.context, {"erp": {"destination": {"can_reverse": True}}})
    erp = Ledger(site.store, site.context, dataset_id, routes["erp"])
    delivery_id = erp.seal(an_order(1001))
    erp.apply(delivery_id)
    erp.run(lambda tx: operating.reverse(tx, delivery_id, "posted twice"))
    stick_undo(erp, delivery_id)
    return erp, f"/deliveries/{delivery_id}"


def test_a_stuck_undo_offers_to_be_tried_again_or_given_up_with_a_warning(
    stuck: tuple[Ledger, str], client: TestClient
):
    shown = page(client, stuck[1])

    assert fact(shown, "State") == "reversing the reverse is stuck: period closed"
    assert words(shown, "main .actions button") == ["Try the undo again", "Give up the undo"]
    assert GIVE_UP_WARNING in text_of(shown)


def test_a_stuck_undo_is_tried_again_only_with_a_reason(stuck: tuple[Ledger, str], client: TestClient, site: Site):
    read = page(client, stuck[1])

    refused = press(client, read, "Try the undo again")
    done = press(client, read, "Try the undo again", reason="period reopened")

    assert alert_of(refused) == (400, "Trying an undo again needs a reason.")
    assert (done.status_code, done.headers["location"]) == (303, stuck[1])
    after = page(client, stuck[1])
    assert fact(after, "State") == "reversing period reopened"
    assert after.select("main .actions") == []
    assert ("update", "period reopened") in [each[1:] for each in site.audited("fcon.delivery")]


def test_a_stuck_undo_given_up_is_applied_saying_the_destination_may_be_half_undone(
    stuck: tuple[Ledger, str], client: TestClient
):
    read = page(client, stuck[1])

    refused = press(client, read, "Give up the undo")
    done = press(client, read, "Give up the undo", reason="left as posted")

    assert alert_of(refused) == (400, "Giving up an undo needs a reason.")
    assert done.status_code == 303
    assert fact(page(client, stuck[1]), "State") == f"applied {operating.GAVE_UP}left as posted"


def test_a_stuck_undo_whose_task_was_retried_by_hand_offers_neither(stuck: tuple[Ledger, str], client: TestClient):
    erp, path = stuck

    def requeue(tx: Transaction) -> None:
        tx.execute(
            "UPDATE fcon.task SET state = 'queued' WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s",
            {"id": UUID(path.rsplit("/", 1)[1])},
        )

    read = page(client, path)
    erp.run(requeue)  # Retry on its task's page, after the delivery's page was read

    assert page(client, path).select("main .actions") == []
    assert press(client, read, "Give up the undo", reason="left as posted").status_code == 409


def test_an_undo_still_to_be_tried_offers_neither(site: Site, client: TestClient):
    dataset_id, routes = a_catalog(site.store, site.context, {"erp": {"destination": {"can_reverse": True}}})
    erp = Ledger(site.store, site.context, dataset_id, routes["erp"])
    delivery_id = erp.seal(an_order(1001))
    erp.apply(delivery_id)
    erp.run(lambda tx: operating.reverse(tx, delivery_id, "posted twice"))

    assert page(client, f"/deliveries/{delivery_id}").select("main .actions") == []


def test_a_viewer_is_refused_skip_and_supersede(ledger: Ledger, client: TestClient, site: Site):
    path = f"/deliveries/{given_up(ledger)}"
    form = form_of(page(client, path), "Skip")
    sent = {str(each["name"]): str(each.get("value", "")) for each in form.select("input")} | {"reason": "why"}
    with signed_in(site, "vera") as viewer:
        token = page(viewer, "/").select_one("input[name=csrf_token]")
        assert token is not None
        data = sent | {"csrf_token": str(token["value"])}
        skipped = viewer.post(f"{path}/skip", data=data)
        superseded = viewer.post(f"{path}/supersede", data=data | {"by": str(uuid4())})

    assert (skipped.status_code, superseded.status_code) == (403, 403)
    assert fact(page(client, path), "State").startswith("failed")
