"""What a delivery sent, change by change, as its page's service gives it (dashboard-pages, #188).

Beside each change its source's record and what was there before; no value is read for a person who
may not see personal data; a delete the destination skips was not sent.
"""

from uuid import UUID

import pytest
from gate_kit import new_route
from server_kit import Ledger, a_catalog, an_order

from fcon_server.delivery import one_delivery, recording, sending
from fcon_server.delivery.one_delivery import AnswersPage, AnswersWanted
from fcon_server.delivery.recording import Answer
from fcon_server.delivery.seen import Missing, SeenChange, SeenField
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Caller, Role

pytestmark = pytest.mark.database

DAY = [{"day": "2026-10-18"}]


def sent(ledger: Ledger, delivery_id: UUID, *, may_see: bool = True) -> AnswersPage:
    caller = Caller(ledger.tenant, Role.OPERATOR, may_see_personal_data=may_see)
    return one_delivery.delivery_answers(ledger.store, caller, delivery_id, AnswersWanted())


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


def test_a_replaced_slices_change_is_beside_what_the_slice_had(store: Store, tenant: Context):
    dataset_id, routes = a_catalog(store, tenant, {"archive": {"write_mode": "replace_slice"}})
    archive = Ledger(store, tenant, dataset_id, routes["archive"])
    first = delivered(archive, an_order(1001, amount="100.00"))
    second = delivered(archive, an_order(1001, amount="110.00"), an_order(1002), whole=True)

    changed, new = sent(archive, second).changes
    assert (field(changed, "amount").now, new.kind) == ("100.00", "new")

    forget = "DELETE FROM fcon.delivery_answer WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s"
    archive.run(lambda tx: tx.execute(forget, {"id": first}))
    assert sent(archive, second).changes[0].known_from == "not known"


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
