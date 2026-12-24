"""One record followed by its key: now, version by version, and on each route (dashboard-pages, design decision 4; R7.16)."""

from collections.abc import Callable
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
from server_kit import Ledger, a_catalog, an_order

from fcon_server.data import history
from fcon_server.data.history import History, NoSuchRecordError, Place, follow_record, place_of
from fcon_server.store.context import Context
from fcon_server.store.errors import NotFoundError
from fcon_server.users.rights import Caller, Role

pytestmark = pytest.mark.database


def followed(ledger: Ledger, key: str = "1002", start: Place | None = None, caller: Caller | None = None) -> History:
    return follow_record(ledger.store, caller or viewer_of(ledger), name_of(ledger), key, start)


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


@pytest.mark.parametrize("limit", ["LOOKED_THROUGH", "_BLOCKS_READ"])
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
    assert (route.delivery_id, route.sent_as, route.reason) == (None, None, None)  # an operator's


def test_an_operator_sees_the_delivery_and_what_it_was_sent_as(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001), an_order(1002))
    warehouse.apply(delivery_id)

    [route] = followed(warehouse, caller=operator_of(warehouse)).routes

    assert (route.delivery_id, route.sent_as) == (delivery_id, "1002")


def test_a_record_in_an_earlier_block_of_the_answers_is_found(warehouse: Ledger, database_url: str):
    first = warehouse.seal(an_order(1002))
    warehouse.apply(first)
    second = warehouse.seal(an_order(1003))
    warehouse.apply(second)
    with psycopg.connect(database_url) as connection:  # the first delivery's answers in two blocks
        connection.execute(
            "UPDATE fcon.delivery_answer SET delivery_id = %s, block_number = 1 WHERE delivery_id = %s", [first, second]
        )

    [route] = followed(warehouse, caller=operator_of(warehouse)).routes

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
