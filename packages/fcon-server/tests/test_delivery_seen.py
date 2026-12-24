"""One change as a person sees it: its title, what matters first, what differs, and nothing of it without the right (approvals)."""

from decimal import Decimal
from fractions import Fraction
from typing import Any
from uuid import UUID

import pytest

from fcon_sdk.core.gate_approved import CHANGED_SINCE
from fcon_sdk.review import Review
from fcon_server.delivery.kept import KeptChange
from fcon_server.delivery.seen import Missing, SeenField, biggest_move, hidden, seen

MILK = {"item": 1001, "name": "Milk 1 l", "price": "200.00", "vat": 5}
WAS = {"item": 1001, "name": "Milk 1 l", "price": Decimal("100.00"), "vat": 5, "shelf": "A3"}


def kept_change(**values: Any) -> KeptChange:
    given: dict[str, Any] = {
        "op": "upsert",
        "record": MILK,
        "current": WAS,
        "known_from": "destination",
        "rule": "price-moves",
        "line": "price moves over 30%",
        "why": "price moves from 100.00 to 200.00",
        **values,
    }
    return KeptChange("1001#0", "1001", sent_key="1001", commit_number=1, block_number=0, row_index=0, **given)


def test_what_matters_most_comes_first_then_what_differs_then_the_rest():
    change = seen(kept_change(), {**MILK, "cost": "80.00"}, Review(title="name", fields=("vat",)), behind=2)

    assert [field.name for field in change.fields] == ["vat", "price", "item", "name", "cost", "shelf"]
    assert [field.name for field in change.fields if field.is_changed] == ["price"]
    assert (change.title, change.key, change.kind, change.behind) == ("Milk 1 l", "1001", "update", 2)
    assert change.why == "price moves from 100.00 to 200.00"


def test_a_field_the_destination_does_not_give_comes_after_those_that_moved():
    change = seen(kept_change(current={"price": "100.00"}), Missing.NOT_KNOWN, None, behind=0)

    assert [(field.name, field.is_changed) for field in change.fields][:2] == [("price", True), ("item", True)]


def test_a_field_is_shown_as_the_source_what_is_sent_and_the_destination_have_it():
    change = seen(kept_change(), {"price": "180.00"}, None, behind=0)
    by_name = {field.name: field for field in change.fields}

    assert by_name["price"] == SeenField("price", "180.00", "200.00", Decimal("100.00"), True, False, Fraction(1))
    assert by_name["shelf"] == SeenField("shelf", Missing.NOT_THERE, Missing.NOT_THERE, "A3", False, False, None)


@pytest.mark.parametrize(
    ("values", "kind", "changed"),
    [
        ({"current": None}, "new", []),
        ({"current": None, "known_from": "not known"}, "update", []),
        ({"op": "delete", "record": None}, "delete", []),
        ({"record": {**MILK, "price": Decimal("100.0")}}, "update", []),
        ({"record": {**MILK, "colour": None}}, "update", ["price", "colour"]),
    ],
    ids=["new", "not-known", "delete", "same-number", "a-field-more"],
)
def test_what_differs_is_marked_where_both_are_known(values: dict[str, Any], kind: str, changed: list[str]):
    change = seen(kept_change(**values), Missing.NOT_KNOWN, None, behind=0)

    assert (change.kind, [field.name for field in change.fields if field.is_changed]) == (kind, changed)


def test_a_record_the_source_no_longer_has_or_no_longer_keeps_is_told_apart():
    assert seen(kept_change(), Missing.NOT_KNOWN, None, 0).source_is == Missing.NOT_KNOWN
    assert seen(kept_change(), Missing.NOT_THERE, None, 0).source_is == Missing.NOT_THERE
    assert seen(kept_change(), MILK, None, 0).source_is is None


def test_a_deleted_record_is_titled_by_what_the_destination_has():
    gone = kept_change(op="delete", record=None)

    assert seen(gone, Missing.NOT_THERE, Review(title="name"), 0).title == "Milk 1 l"
    assert seen(gone, Missing.NOT_THERE, Review(title="label"), 0).title is None


def test_a_change_that_waits_again_since_its_approval_is_marked():
    again = kept_change(line=CHANGED_SINCE, why=CHANGED_SINCE)

    assert seen(again, MILK, None, 0).is_changed_since
    assert hidden(again, 0).is_changed_since
    assert not seen(kept_change(), MILK, None, 0).is_changed_since


def test_without_the_right_to_see_personal_data_only_the_key_and_the_rule_are_left():
    change = hidden(kept_change(), behind=1)

    assert (change.key, change.rule, change.why, change.behind) == ("1001", "price-moves", "price moves over 30%", 1)
    assert (change.title, change.fields, change.known_from, change.is_hidden) == (None, (), None, True)
    assert not any(value in repr(change) for value in ("100.00", "200.00", "Milk"))


@pytest.mark.parametrize(
    ("values", "review", "move"),
    [
        ({}, None, Fraction(1)),
        ({"record": {**MILK, "price": "50.00", "vat": 20}}, None, Fraction(3)),
        ({"record": {**MILK, "price": "50.00", "vat": 20}}, Review(fields=("price",)), Fraction(1, 2)),
        ({"record": {**MILK, "vat": 20, "price": "100"}}, Review(fields=("price", "size")), Fraction(0)),
        ({"current": {**WAS, "price": 0}}, None, Fraction(0)),
        ({"current": None}, None, Fraction(0)),
        ({"op": "delete", "record": None}, None, Fraction(0)),
        ({"record": {"name": "Milk 2 l"}}, None, Fraction(0)),
    ],
    ids=["price", "biggest", "named", "named-same", "from-zero", "new", "delete", "text"],
)
def test_the_size_of_a_change_is_the_largest_share_a_field_that_matters_moved_by(
    values: dict[str, Any], review: Review | None, move: Fraction
):
    assert biggest_move(kept_change(**values), review) == move


def test_a_change_is_not_printed_with_its_values():
    assert "200.00" not in repr(seen(kept_change(version_id=UUID(int=1)), MILK, None, 0))
