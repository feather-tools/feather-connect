"""One record followed by its key: now, version by version, and on each route (dashboard-pages, design decision 4; R7.16)."""

from collections.abc import Callable
from dataclasses import replace
from typing import get_args
from uuid import uuid4

import psycopg
import pytest
from data_kit import (
    DAY_18,
    define_also,
    mark,
    name_of,
    operator_of,
    refuse,
    slice_id_of,
    viewer_of,
    wait,
)
from delivery_kit import fail, try_again
from gate_kit import NewRoute, Shop, approve, deliver, deliver_all, new_route, reject, send
from server_kit import Ledger, a_catalog, an_order

from fcon_sdk.changes import Change
from fcon_server.data import history
from fcon_server.data.blocks import BlockRecord, decode_records
from fcon_server.data.history import History, NoSuchRecordError, Place, follow_record, place_of
from fcon_server.data.masking import HIDDEN
from fcon_server.delivery import ledger, operating, recording
from fcon_server.delivery.ledger import DeliveryState
from fcon_server.delivery.starting import start_route
from fcon_server.store.context import Context
from fcon_server.store.errors import NotFoundError
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role

pytestmark = pytest.mark.database


@pytest.fixture
def route(store: Store, tenant: Context) -> NewRoute:
    return new_route(store, tenant)


def followed(ledger: Ledger, key: str = "1002", start: Place | None = None, caller: Caller | None = None) -> History:
    return follow_record(ledger.store, caller or viewer_of(ledger), name_of(ledger), key, start)


def personal_of(ledger: Ledger) -> Caller:
    """An operator who may see personal data."""
    return replace(operator_of(ledger), may_see_personal_data=True)


def lines(shown: History) -> list[tuple[int, str, str, tuple[str, ...] | None]]:
    return [(each.number, each.slice_name, each.change, each.differs) for each in shown.versions]


def test_a_record_is_shown_as_it_is_now_with_the_versions_that_changed_it(warehouse: Ledger):
    warehouse.read_in(an_order(1001), an_order(1002))
    warehouse.read_in(an_order(1001, amount="11.00"))
    warehouse.read_in(an_order(1002, amount="12.00"))

    shown = followed(warehouse)

    assert (shown.fields["amount"], shown.is_present, shown.last_changed_by) == ("12.00", True, 3)
    assert lines(shown) == [(3, "18 Oct 2026", "changed", ("amount",)), (1, "18 Oct 2026", "added", ())]
    assert (shown.further, shown.ended) == (None, None)


def test_a_deleted_record_is_followed_to_its_deletion(warehouse: Ledger):
    warehouse.read_in(an_order(1001), an_order(1002), slices=[DAY_18])
    warehouse.read_in(an_order(1001), slices=[DAY_18])

    shown = followed(warehouse)

    assert not shown.is_present
    assert [each.change for each in shown.versions] == ["deleted", "added"]


def test_a_record_that_moved_is_followed_into_the_slice_it_came_from(warehouse: Ledger):
    warehouse.read_in(an_order(1001), an_order(1002))
    warehouse.read_in(an_order(1002, day="2026-10-19"))
    warehouse.read_in(an_order(1001, amount="12.00"))

    shown = followed(warehouse)

    assert shown.slice_name == "19 Oct 2026"
    assert [(each.number, each.slice_name, each.moved_from) for each in shown.versions] == [
        (1, "19 Oct 2026", "18 Oct 2026"),
        (1, "18 Oct 2026", None),
    ]


def test_a_personal_field_is_hidden_and_still_named_where_it_changed(warehouse: Ledger):
    define_also(warehouse, personal=["customer"])
    warehouse.read_in(an_order(1002) | {"customer": "Asha Rao"})
    warehouse.read_in(an_order(1002) | {"customer": "Ravi Menon"})

    shown = followed(warehouse)

    assert shown.fields["customer"] == "****"
    assert shown.versions[0].differs == ("customer",)


@pytest.mark.parametrize("limit", ["LOOKED_THROUGH", "BLOCKS_READ"])
def test_a_page_looks_through_so_much_and_says_where_to_go_on(
    warehouse: Ledger, monkeypatch: pytest.MonkeyPatch, limit: str
):
    for amount in ("1.00", "2.00", "3.00"):
        warehouse.read_in(an_order(1002, amount=amount))
    monkeypatch.setattr(history, limit, 2)

    first = followed(warehouse)
    assert first.further is not None
    second = followed(warehouse, start=place_of(first.further.text()))

    assert lines(first) == [(3, "18 Oct 2026", "changed", ("amount",)), (2, "18 Oct 2026", "changed", None)]
    assert (lines(second), second.further) == ([(1, "18 Oct 2026", "added", ())], None)
    assert second.fields["amount"] == "3.00"


def test_a_version_of_more_blocks_than_a_page_reads_is_not_looked_through(
    warehouse: Ledger, monkeypatch: pytest.MonkeyPatch
):
    warehouse.read_in(*(an_order(1001 + each) for each in range(4)), block_size=1)
    warehouse.read_in(an_order(1002, amount="12.00"))
    monkeypatch.setattr(history, "BLOCKS_READ", 3)
    decoded = counting(monkeypatch)

    first = followed(warehouse)
    assert first.further is not None
    second = followed(warehouse, start=first.further)

    assert (lines(first), first.fields["amount"]) == ([(2, "18 Oct 2026", "changed", None)], "12.00")
    assert lines(second) == []
    assert second.ended == (
        "Version 1 holds more than 3 blocks of records, too many to look through here:"
        " what it and those before it did is not shown."
    )
    assert decoded == ["12.00", "12.00"]


def test_a_record_last_changed_by_a_version_of_too_many_blocks_says_why_no_field_is_shown(
    warehouse: Ledger, monkeypatch: pytest.MonkeyPatch
):
    warehouse.read_in(*(an_order(1001 + each) for each in range(4)), block_size=1)
    monkeypatch.setattr(history, "BLOCKS_READ", 3)
    decoded = counting(monkeypatch)

    shown = followed(warehouse)

    assert (shown.fields, decoded) == ({}, [])
    assert shown.no_fields == "Version 1 holds more than 3 blocks of records, too many to look through here."


def test_the_block_that_holds_the_record_is_read_once(warehouse: Ledger, monkeypatch: pytest.MonkeyPatch):
    warehouse.read_in(an_order(1002))
    decoded = counting(monkeypatch)

    followed(warehouse)

    assert decoded == ["10.00"]


def counting(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """The amount of the first record of each block decoded from here on."""
    decoded: list[object] = []

    def decode(data: bytes) -> list[BlockRecord]:
        records = decode_records(data)
        decoded.append(str(records[0].fields["amount"]))
        return records

    monkeypatch.setattr(history, "decode_records", decode)
    return decoded


def test_the_history_stops_where_versions_are_no_longer_kept(warehouse: Ledger):
    for amount in ("1.00", "2.00"):
        warehouse.read_in(an_order(1002, amount=amount))
    mark(warehouse, 1, "expired")

    shown = followed(warehouse)

    assert lines(shown) == [(2, "18 Oct 2026", "changed", None)]
    assert shown.ended == "The records of version 1 and those before it are no longer kept."


def test_a_record_whose_last_version_is_no_longer_kept_has_no_fields_to_show(warehouse: Ledger):
    warehouse.read_in(an_order(1002))
    mark(warehouse, 1, "lost")

    shown = followed(warehouse)

    assert (shown.fields, shown.versions) == ({}, ())


def test_an_earlier_copy_left_out_of_a_version_is_not_shown(warehouse: Ledger):
    warehouse.read_in(an_order(1002), an_order(1002, amount="12.00"))

    assert followed(warehouse).fields["amount"] == "12.00"


KEYS = ["10 02", "10\t02", "10\n02", "10\u200b02", "10\u00a002", "\U0001f468\u200d\U0001f467", "~"]


@pytest.mark.parametrize("key", KEYS)
def test_a_key_of_any_characters_is_followed(warehouse: Ledger, key: str):
    warehouse.read_in(an_order(1001) | {"order_id": key})

    assert followed(warehouse, key).fields["order_id"] == key


@pytest.mark.parametrize("key", ["9999", "10\x0002", ""])
def test_a_key_the_dataset_never_had_is_said_to_be(warehouse: Ledger, key: str):
    warehouse.read_in(an_order(1002))

    with pytest.raises(NoSuchRecordError) as refusal:
        followed(warehouse, key)

    assert (refusal.value.key, refusal.value.dataset.name) == (key, name_of(warehouse))


def test_another_tenants_dataset_is_not_found(warehouse: Ledger, new_tenant: Callable[[], Context]):
    warehouse.read_in(an_order(1002))

    with pytest.raises(NotFoundError):
        followed(warehouse, caller=Caller(new_tenant(), Role.VIEWER))


def test_a_start_in_a_slice_the_dataset_has_not_is_not_found(warehouse: Ledger, tenant: Context):
    warehouse.read_in(an_order(1002))
    dataset_id, routes = a_catalog(warehouse.store, tenant, {"other": {}})
    other = Ledger(warehouse.store, warehouse.tenant, dataset_id, routes["other"])
    other.read_in(an_order(1002))

    for slice_id in (uuid4(), slice_id_of(other)):
        with pytest.raises(NotFoundError):
            followed(warehouse, start=Place(slice_id, 9))


@pytest.mark.parametrize("text", ["", "3", "x~y", "3~y", f"-3~{uuid4()}", f"{'9' * 19}~{uuid4()}"])
def test_a_place_that_does_not_read_back_is_none(text: str):
    assert place_of(text) is None


# -- on the routes ---------------------------------------------------------------------------------


def test_a_record_not_sent_yet_says_so(warehouse: Ledger):
    warehouse.seal(an_order(1002))

    [route] = followed(warehouse).routes

    assert (route.route, route.outcome, route.at) == (name_of(warehouse, warehouse.route_id), "not sent yet", None)


def test_an_applied_record_shows_the_destinations_id_and_when(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1002))
    warehouse.apply(delivery_id)

    [route] = followed(warehouse).routes

    assert (route.outcome, route.dest_id, route.at is not None) == ("applied", "W-1002", True)
    assert (route.sent_as, route.delivery_id) == (HIDDEN, None)  # the delivery is an operator's


def test_an_operator_sees_the_delivery_too(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001), an_order(1002))
    warehouse.apply(delivery_id)

    [route] = followed(warehouse, caller=operator_of(warehouse)).routes

    assert (route.delivery_id, route.sent_as) == (delivery_id, HIDDEN)


def test_a_record_in_an_earlier_block_of_the_answers_is_found(warehouse: Ledger, database_url: str):
    first = warehouse.seal(an_order(1002))
    warehouse.apply(first)
    second = warehouse.seal(an_order(1003))
    warehouse.apply(second)
    with psycopg.connect(database_url) as connection:  # the first delivery's answers in two blocks
        connection.execute(
            "UPDATE fcon.delivery_answer SET delivery_id = %s, block_number = 1 WHERE delivery_id = %s", [first, second]
        )

    [route] = followed(warehouse, caller=personal_of(warehouse)).routes

    assert route.sent_as == "1002"


def test_a_deleted_record_is_deleted_at_the_destination(warehouse: Ledger):
    warehouse.apply(warehouse.seal(an_order(1001), an_order(1002), slices=[DAY_18]))
    warehouse.apply(warehouse.seal(an_order(1001), slices=[DAY_18]))

    [route] = followed(warehouse).routes

    assert route.outcome == "deleted"


def test_a_refused_record_waits_for_an_operator_and_only_they_see_why(warehouse: Ledger):
    refuse(warehouse, warehouse.seal(an_order(1002)))

    [seen] = followed(warehouse).routes
    [known] = followed(warehouse, caller=operator_of(warehouse)).routes

    assert (seen.outcome, seen.reason) == ("refused; set aside, waiting for an operator", None)
    assert known.reason == "credit limit exceeded"


def test_a_failed_deliverys_error_is_why_and_only_an_operator_sees_it(warehouse: Ledger):
    fail(warehouse, warehouse.seal(an_order(1002)), "the warehouse failed the slice")

    [seen] = followed(warehouse).routes
    [known] = followed(warehouse, caller=operator_of(warehouse)).routes

    assert (seen.outcome, seen.reason) == ("failed; its delivery waits for an operator", None)
    assert known.reason == "the warehouse failed the slice"


def test_a_failed_catch_up_says_its_error_not_why_it_was_made(warehouse: Ledger):
    first = warehouse.seal(an_order(1002))
    fail(warehouse, first, "down")
    catch_up = warehouse.run(lambda tx: operating.skip(tx, first, "rebuilt"))
    assert catch_up is not None
    fail(warehouse, catch_up, "the warehouse failed the slice")

    [known] = followed(warehouse, caller=operator_of(warehouse)).routes

    assert known.reason == "the warehouse failed the slice"


def test_a_delivery_being_tried_again_says_so_and_why(warehouse: Ledger):
    try_again(warehouse, warehouse.seal(an_order(1002)), "timed out")

    [known] = followed(warehouse, caller=operator_of(warehouse)).routes

    assert (known.outcome, known.reason) == (history.BEING_TRIED_AGAIN, "timed out")
    assert known.retrying is not None and (known.retrying.tries, known.retrying.of) == (1, 6)
    assert followed(warehouse).routes[0].retrying is None


def test_a_first_try_parked_for_its_budget_says_it_is_tried_again(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1002))
    try_again(warehouse, delivery_id, "waits for the budget shop-api")
    warehouse.run(lambda tx: ledger.wait_for_budget(tx, ledger.read(tx, delivery_id, held=True)))

    [known] = followed(warehouse, caller=operator_of(warehouse)).routes

    assert (known.outcome, known.reason) == (history.BEING_TRIED_AGAIN, "waits for the budget shop-api")


def test_a_delivery_whose_answers_are_gone_has_no_key_to_show(warehouse: Ledger, database_url: str):
    delivery_id = warehouse.seal(an_order(1002))
    warehouse.apply(delivery_id)
    with psycopg.connect(database_url) as connection:
        connection.execute("DELETE FROM fcon.delivery_answer WHERE delivery_id = %s", [delivery_id])

    [route] = followed(warehouse, caller=operator_of(warehouse)).routes

    assert (route.outcome, route.sent_as) == ("applied", None)


@pytest.mark.parametrize(
    ("waits_for", "outcome"),
    [
        ("approval", "waits for approval"),
        ("parent", "waits for its parent record"),
        ("earlier", "waits behind an earlier change"),
    ],
)
def test_a_waiting_record_says_what_it_waits_for(warehouse: Ledger, waits_for: str, outcome: str):
    wait(warehouse, warehouse.seal(an_order(1002)), "1002", waits_for)

    [route] = followed(warehouse).routes

    assert route.outcome == outcome


def test_a_record_being_taken_back_says_so(warehouse: Ledger, database_url: str):
    delivery_id = warehouse.seal(an_order(1002))
    warehouse.apply(delivery_id)
    with psycopg.connect(database_url) as connection:
        connection.execute("UPDATE fcon.delivery SET state = 'reversed' WHERE id = %s", [delivery_id])

    [route] = followed(warehouse).routes

    assert route.outcome == "reversed"


# -- what the record was sent as, and its last change's delivery -----------------------------------


def sent_as_an_address(ledger: Ledger) -> None:
    """The record goes to the destination under an e-mail address, which is its id there too."""

    def by_address(change: Change) -> list[Change]:
        return [replace(change, key="asha@example.com")]

    shop = Shop(shape_of=by_address)
    deliver(ledger, shop, an_order(1002))
    with_id = "UPDATE fcon.cross_reference SET destination_id = 'asha@example.com' WHERE tenant_id = %(tenant_id)s"
    ledger.run(lambda tx: tx.execute(with_id))


def test_the_key_it_was_sent_as_is_only_for_one_who_may_see_personal_data(warehouse: Ledger):
    sent_as_an_address(warehouse)

    [seen] = followed(warehouse, caller=operator_of(warehouse)).routes
    [known] = followed(warehouse, caller=personal_of(warehouse)).routes

    assert (seen.sent_as, seen.dest_id) == (HIDDEN, HIDDEN)
    assert (known.sent_as, known.dest_id) == ("asha@example.com", "asha@example.com")


def test_an_id_that_may_be_the_key_sent_is_hidden_when_the_answers_are_gone(warehouse: Ledger, database_url: str):
    sent_as_an_address(warehouse)
    with psycopg.connect(database_url) as connection:
        connection.execute("DELETE FROM fcon.delivery_answer")

    [route] = followed(warehouse).routes

    assert (route.sent_as, route.dest_id) == (None, HIDDEN)


def test_a_change_held_with_its_whole_delivery_is_the_last_outcome(route: NewRoute):
    orders, shop = route({"approval": "every-delivery"}), Shop()
    said = [outcome(orders, shop, an_order(1002))]
    approve(orders)
    deliver_all(orders, shop)
    said.append(now(orders))
    said.append(outcome(orders, shop, an_order(1002, amount="12.00")))
    reject(orders)
    said.append(now(orders))

    assert said == [
        "waits for approval; with its whole delivery",
        "applied",
        "waits for approval; with its whole delivery",
        "rejected; with its whole delivery",
    ]


def outcome(orders: Ledger, shop: Shop, order: dict[str, object]) -> str:
    """How the record stands once the order is delivered."""
    deliver(orders, shop, order)
    return now(orders)


def now(orders: Ledger) -> str:
    """How the record stands on the route."""
    [route] = followed(orders).routes
    return route.outcome


def test_a_new_change_not_sent_yet_or_failed_is_the_last_outcome(warehouse: Ledger):
    warehouse.apply(warehouse.seal(an_order(1002)))
    delivery_id = warehouse.seal(an_order(1002, amount="12.00"))
    waits = now(warehouse)
    warehouse.run(lambda tx: recording.fail(tx, warehouse.started(delivery_id), "lasting", "the shop is closed"))

    [seen] = followed(warehouse).routes
    [known] = followed(warehouse, caller=operator_of(warehouse)).routes

    assert waits == "waits to be sent"
    assert (seen.outcome, seen.dest_id, seen.delivery_id) == (
        "failed; its delivery waits for an operator",
        "W-1002",
        None,
    )
    assert known.delivery_id == delivery_id


def test_a_first_delivery_that_failed_is_not_only_not_sent_yet(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1002))
    warehouse.run(lambda tx: recording.fail(tx, warehouse.started(delivery_id), "lasting", "the shop is closed"))

    assert now(warehouse) == "failed; its delivery waits for an operator"


def test_a_later_change_of_another_record_says_nothing_of_this_one(warehouse: Ledger):
    warehouse.apply(warehouse.seal(an_order(1002)))
    warehouse.seal(an_order(1001))

    assert now(warehouse) == "applied"


def test_a_slices_state_sent_since_counts_as_its_last_change(warehouse: Ledger):
    warehouse.apply(warehouse.seal(an_order(1002)))
    warehouse.run(lambda tx: start_route(tx, warehouse.route_id, "added"))

    assert now(warehouse) == "waits to be sent"


def test_every_state_of_a_delivery_has_its_words():
    assert set(history._OF_DELIVERY) == set(get_args(DeliveryState.__value__))  # pyright: ignore[reportPrivateUsage]


def test_a_change_let_go_is_the_last_outcome_until_it_is_taken(route: NewRoute):
    """At 10.00 there; 20.00 waited, was approved, and its delivery failed: the destination has 10.00 still."""
    orders, shop = route({"approval-rule.big": "amount > 15.00"}), Shop()
    deliver(orders, shop, an_order(1002))
    deliver(orders, shop, an_order(1002, amount="20.00"))
    assert now(orders) == "waits for approval"
    released = approve(orders)
    assert released is not None

    assert now(orders) == "waits to be sent"
    attempt = orders.started(released)
    assert now(orders) == "being sent"
    orders.run(lambda tx: recording.fail(tx, attempt, "lasting", "no answer"))
    [on] = followed(orders, caller=operator_of(orders)).routes
    assert (on.outcome, on.delivery_id) == ("failed; its delivery waits for an operator", released)


def test_a_change_let_go_and_taken_is_applied(route: NewRoute):
    orders, shop = route({"approval-rule.big": "amount > 15.00"}), Shop()
    deliver(orders, shop, an_order(1002, amount="20.00"))
    released = approve(orders)
    assert released is not None
    assert send(orders, shop, orders.started(released)) == "applied"

    [on] = followed(orders, caller=operator_of(orders)).routes
    assert (on.outcome, on.delivery_id) == ("applied", released)
