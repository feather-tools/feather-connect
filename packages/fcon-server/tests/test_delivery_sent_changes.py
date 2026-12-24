"""What a delivery sent, change by change, as its page's service gives it (dashboard-pages, #188).

Beside each change its source's record and what was there before; no value is read for a person who
may not see personal data; a delete the destination skips was not sent.
"""

from dataclasses import replace
from uuid import UUID

import pytest
from data_kit import define_also
from gate_kit import OVER_TWO, Shop, approve, deliver, new_route, send
from server_kit import Ledger, a_catalog, an_order

from fcon_server.delivery import one_delivery, recording, sending, sent_changes
from fcon_server.delivery.one_delivery import AnswersPage, AnswersWanted
from fcon_server.delivery.recording import Answer
from fcon_server.delivery.seen import Missing, SeenChange, SeenField
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Caller, Role

pytestmark = pytest.mark.database

DAY = [{"day": "2026-10-18"}]


def sent(
    ledger: Ledger, delivery_id: UUID, wanted: AnswersWanted | None = None, *, may_see: bool = True
) -> AnswersPage:
    caller = Caller(ledger.tenant, Role.OPERATOR, may_see_personal_data=may_see)
    return one_delivery.delivery_answers(ledger.store, caller, delivery_id, wanted or AnswersWanted())


def field(change: SeenChange, name: str) -> SeenField:
    return next(each for each in change.fields if each.name == name)


def delivered(ledger: Ledger, *records: dict[str, object], whole: bool = False) -> UUID:
    delivery_id = ledger.seal(*records, slices=DAY if whole else None)
    ledger.apply(delivery_id)
    return delivery_id


def test_each_change_is_beside_its_source_and_what_was_there(warehouse: Ledger):
    delivered(warehouse, an_order(1001, amount="100.00"))
    second = delivered(warehouse, an_order(1001, amount="110.00"), an_order(1002))
    delivered(warehouse, an_order(1001, amount="120.00"))

    page = sent(warehouse, second)

    changed, new = page.changes
    amount = field(changed, "amount")
    assert (amount.source, amount.sent, amount.now) == ("110.00", "110.00", "100.00")
    assert (changed.kind, new.kind) == ("update", "new")
    assert page.sees_values


def test_a_replaced_slices_change_is_beside_what_the_slice_had(archive: Ledger):
    first = delivered(archive, an_order(1001, amount="100.00"))
    second = delivered(archive, an_order(1001, amount="110.00"), an_order(1002), whole=True)

    changed, new = sent(archive, second).changes
    assert (field(changed, "amount").now, new.kind) == ("100.00", "new")

    forget = "DELETE FROM fcon.delivery_answer WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s"
    archive.run(lambda tx: tx.execute(forget, {"id": first}))
    assert sent(archive, second).changes[0].known_from == "not known"


@pytest.fixture
def archive(store: Store, tenant: Context) -> Ledger:
    """A route that replaces whole slices."""
    dataset_id, routes = a_catalog(store, tenant, {"archive": {"write_mode": "replace_slice"}})
    return Ledger(store, tenant, dataset_id, routes["archive"])


def left_out(page: AnswersPage) -> tuple[list[tuple[str, str | None]], int | None]:
    """The records the replacement left out, each with what became of it, and how many it says there are."""
    assert page.left_out is not None
    return [(each.key, each.kind) for each in page.left_out.changes], page.left_out.count


def test_what_a_replacement_left_out_is_shown_as_deleted(archive: Ledger):
    first = delivered(archive, an_order(1001, amount="77.00"), an_order(1002), an_order(1003))
    second = delivered(archive, an_order(1001), whole=True)

    page, hidden = sent(archive, second), sent(archive, second, may_see=False)

    assert [each.key for each in page.changes] == ["1001"]
    assert left_out(page) == ([("1002", "delete"), ("1003", "delete")], 2)
    assert page.left_out is not None and field(page.left_out.changes[0], "amount").now == "10.00"
    assert left_out(hidden) == left_out(page)
    assert hidden.left_out is not None and hidden.left_out.changes[0].fields == () and "10.00" not in repr(hidden)
    assert sent(archive, first).left_out is None


def test_a_slice_replaced_by_nothing_lost_all_it_had(archive: Ledger):
    delivered(archive, an_order(1001), an_order(1002))
    emptied = delivered(replace(archive, allows_empty=True), whole=True)

    assert left_out(sent(archive, emptied)) == ([("1001", "delete"), ("1002", "delete")], 2)


def test_what_was_left_out_is_on_the_first_page_and_found_by_its_key(archive: Ledger, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sent_changes, "LEFT_OUT_SHOWN", 1)
    delivered(archive, an_order(1001), an_order(1002), an_order(1003))
    second = delivered(archive, an_order(1001), whole=True)

    assert left_out(sent(archive, second)) == ([("1002", "delete")], 2)
    assert left_out(sent(archive, second, AnswersWanted(key="1003"))) == ([("1003", "delete")], 1)
    assert sent(archive, second, AnswersWanted(key="1001")).left_out is None
    assert sent(archive, second, AnswersWanted(outcome="applied")).left_out is None


@pytest.mark.parametrize("forgotten", ["before", "sent"])
def test_what_was_left_out_can_not_be_told_without_the_answers(archive: Ledger, forgotten: str):
    first = delivered(archive, an_order(1001), an_order(1002))
    second = delivered(archive, an_order(1001), whole=True)
    forget = "DELETE FROM fcon.delivery_answer WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s"
    archive.run(lambda tx: tx.execute(forget, {"id": first if forgotten == "before" else second}))

    assert left_out(sent(archive, second)) == ([], None)


def test_a_record_split_in_two_that_was_left_out_counts_once(store: Store, tenant: Context):
    in_two = Shop(shape_of=lambda change: [replace(change, change_id=f"{change.key}#{part}") for part in (1, 2)])
    orders = new_route(store, tenant)(
        {"mass-delete-number": "none", "mass-delete-share": "none"}, write_mode="replace_slice"
    )
    deliver(orders, in_two, an_order(1001), an_order(1002))
    second = orders.seal(an_order(1001), slices=DAY)
    assert send(orders, in_two, orders.started(second)) == "applied"

    assert left_out(sent(orders, second)) == ([("1002", "delete"), ("1002", "delete")], 1)


def test_nothing_is_left_out_until_the_replacement_is_done(archive: Ledger):
    delivered(archive, an_order(1001), an_order(1002))
    second = archive.seal(an_order(1001), slices=DAY)

    assert sent(archive, second).left_out is None


def test_the_records_an_approver_let_go_are_the_ones_left_out(store: Store, tenant: Context):
    orders = new_route(store, tenant)(OVER_TWO, write_mode="replace_slice")
    shop = Shop()
    deliver(orders, shop, *(an_order(number) for number in range(1001, 1005)))
    held = orders.seal(an_order(1001, amount="11.00"), slices=DAY)
    deliver_held(orders, shop, held)

    page = sent(orders, held)

    assert [(each.key, each.kind) for each in page.changes] == [("1001", "update")]
    assert left_out(page) == ([("1002", "delete"), ("1003", "delete"), ("1004", "delete")], 3)


def deliver_held(orders: Ledger, shop: Shop, delivery_id: UUID) -> None:
    """Has the delivery held whole, approved and sent."""
    assert send(orders, shop, orders.started(delivery_id)) == "held"
    approve(orders)
    assert send(orders, shop, orders.started(delivery_id)) == "applied"


def test_a_key_a_transform_made_is_no_id_to_show_without_the_right(warehouse: Ledger):
    define_also(warehouse, personal=["email"])
    delivery_id = warehouse.seal(an_order(1001) | {"email": "asha@example.com"}, an_order(1002))
    attempt = warehouse.started(delivery_id)

    def send_as_an_address(tx: Transaction) -> None:
        by_address, by_key = (
            Answer.to(each, "applied", dest_id="asha@example.com" if each.key == "1001" else "W-1002")
            for each in sending.block_changes(tx, attempt, 0).changes
        )
        recording.block_done(tx, attempt, 0, [replace(by_address, sent_key="asha@example.com"), by_key])

    warehouse.run(send_as_an_address)

    hidden, whole = sent(warehouse, delivery_id, may_see=False), sent(warehouse, delivery_id)

    assert [each.destination_id for each in hidden.answers] == ["****", "W-1002"]
    assert "asha" not in repr(hidden)
    assert [each.destination_id for each in whole.answers] == ["asha@example.com", "W-1002"]


def test_the_flows_review_titles_the_records(store: Store, tenant: Context):
    orders = new_route(store, tenant)({}, review={"title": "name", "fields": ["amount"]})
    delivery_id = delivered(orders, {**an_order(1001), "name": "Milk 1 l"})

    [change] = sent(orders, delivery_id).changes

    assert (change.title, change.fields[0].name) == ("Milk 1 l", "amount")


def test_one_who_may_not_see_personal_data_is_given_no_value(warehouse: Ledger):
    delivered(warehouse, an_order(1001, amount="100.00"))
    second = delivered(warehouse, an_order(1001, amount="110.00"))

    page = sent(warehouse, second, may_see=False)

    [change] = page.changes
    assert (change.key, change.kind, change.fields, change.title) == ("1001", "update", (), None)
    assert not page.sees_values and "110.00" not in repr(page)


def test_a_refused_change_says_why_and_a_skipped_delete_was_not_sent(warehouse: Ledger):
    delivered(warehouse, an_order(1001), an_order(1002), an_order(1003))
    delivery_id = warehouse.seal(an_order(1002, amount="12.00"), an_order(1003, amount="13.00"), slices=DAY)
    attempt = warehouse.started(delivery_id)

    def send(tx: Transaction) -> None:
        said = {
            "1001": ("skipped", "deletes are skipped"),
            "1002": ("refused", "too dear"),
            "1003": ("unanswered", None),
        }
        answers = [
            Answer.to(each, said[each.key][0], reason=said[each.key][1])  # pyright: ignore[reportArgumentType]
            for each in sending.block_changes(tx, attempt, 0).changes
        ]
        recording.block_done(tx, attempt, 0, answers)

    warehouse.run(send)
    page = sent(warehouse, delivery_id)

    assert len(page.answers) == 3
    assert [(each.key, each.why) for each in page.changes] == [("1002", "refused: too dear"), ("1003", "unanswered")]


def test_the_delivery_of_a_route_no_longer_in_the_code_is_still_shown(warehouse: Ledger):
    delivery_id = delivered(warehouse, an_order(1001))
    gone = "UPDATE fcon.catalog_entry SET is_in_code = false WHERE tenant_id = %(tenant_id)s AND id = %(id)s"
    warehouse.run(lambda tx: tx.execute(gone, {"id": warehouse.route_id}))

    [change] = sent(warehouse, delivery_id).changes

    assert field(change, "amount").now is Missing.NOT_THERE
