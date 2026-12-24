"""Personal values hidden wherever a page shows a record (dashboard-pages, design decision 2; R10.5)."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from data_kit import define_also
from server_kit import Ledger

from fcon_sdk.core.partitions import Field, Scheme, business_name
from fcon_server.data.masking import HIDDEN, Personal, as_text, personal_of


def personal(ledger: Ledger) -> Personal:
    return ledger.run(lambda tx: personal_of(tx, ledger.dataset_id, "order_id"))


@pytest.mark.parametrize(
    ("value", "text"),
    [
        ("Asha", "Asha"),
        (Decimal("10.00"), "10.00"),
        (True, "true"),
        (False, "false"),
        (datetime(2026, 10, 18, 9, 30, tzinfo=UTC), "2026-10-18T09:30:00+00:00"),
        (date(2026, 10, 18), "2026-10-18"),
        ({"at": Decimal("1.5"), "é": [1]}, '{"at": "1.5", "é": [1]}'),
        ("x" * 501, "x" * 500 + "…"),
    ],
)
def test_a_value_is_shown_as_text(value: object, text: str):
    assert as_text(value) == text


@pytest.mark.parametrize(
    ("personal", "name"),
    [
        (Personal("order_id", frozenset({"customer"})), "**** · store-7 · part 3"),
        (Personal("order_id", frozenset({"store"})), "Who Asha Rao · **** · part 3"),
        (Personal("order_id", is_unreadable=True), "**** · **** · part 3"),
        (Personal("order_id"), "Who Asha Rao · store-7 · part 3"),
    ],
    ids=["a-value", "a-label", "unreadable", "none"],
)
def test_a_part_of_a_slices_name_taken_from_a_personal_field_is_hidden(personal: Personal, name: str):
    scheme = Scheme(
        (Field("who", "value", "customer"), Field("shop", "value", "store"), Field("part", "bucket", "", 8))
    )

    shown = personal.slice_name(scheme, {"who": "Asha Rao", "shop": "7", "part": 3}, {"shop": "store-7"})

    assert shown == name.replace("part 3", business_name(Scheme(scheme.fields[2:]), {"part": 3}))
    assert personal.hides_in_names(scheme) == (HIDDEN in name)


def test_a_personal_field_is_hidden_and_the_others_are_shown():
    shown = Personal("order_id", frozenset({"customer"})).shown(
        {"order_id": 1001, "customer": "Asha Rao", "amount": Decimal("10.00"), "note": None}
    )

    assert shown == {"order_id": "1001", "customer": HIDDEN, "amount": "10.00"}


def test_an_unreadable_definition_hides_all_but_the_key():
    assert Personal("order_id", is_unreadable=True).shown({"order_id": 1001, "amount": 10}) == {
        "order_id": "1001",
        "amount": HIDDEN,
    }


@pytest.mark.database
def test_a_dataset_that_names_no_personal_field_hides_none(warehouse: Ledger):
    assert personal(warehouse) == Personal("order_id")


@pytest.mark.database
def test_what_any_recorded_definition_calls_personal_is_hidden(warehouse: Ledger):
    define_also(warehouse, personal=["customer"])
    define_also(warehouse, personal=["email"], person_key="customer_no")

    assert personal(warehouse) == Personal("order_id", frozenset({"customer", "email", "customer_no"}))


@pytest.mark.database
@pytest.mark.parametrize("items", [{"personal": "customer"}, {"personal": [["a"]]}, {"person_key": 4}])
def test_a_definition_whose_list_can_not_be_read_hides_every_field(warehouse: Ledger, items: dict[str, object]):
    define_also(warehouse, **items)

    assert personal(warehouse).is_unreadable
