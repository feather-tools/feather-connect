"""An approved change against what its destination has just before it is written (approval-gate, design decision 8)."""

from decimal import Decimal

import pytest

from fcon_sdk.boundary.secrets import MASK
from fcon_sdk.changes import Op, Record
from fcon_sdk.core.gate import NoRecord, Piece
from fcon_sdk.core.gate_approved import Since, since_approved

AT_100: Record = {"price": Decimal("100.00"), "stock": 7}
TO_200: Record = {"price": Decimal("200.00")}


@pytest.mark.parametrize(
    ("seen", "now", "since"),
    [
        (AT_100, AT_100, "as seen"),
        ({"price": "100"}, {"price": Decimal("100.00")}, "as seen"),
        (AT_100, {**AT_100, "stock": 3}, "as seen"),
        (AT_100, {"stock": 7}, "as seen"),
        ({"stock": 7}, AT_100, "as seen"),
        ({"price": MASK}, AT_100, "as seen"),
        ({"price": f"key {MASK}"}, AT_100, "as seen"),
        (AT_100, {**AT_100, "price": Decimal("150.00")}, "changed"),
        (AT_100, {**AT_100, "price": None}, "changed"),
        (AT_100, None, "changed"),
        (AT_100, {**AT_100, "price": "200"}, "already there"),
        (NoRecord.NOT_THERE, None, "as seen"),
        (NoRecord.NOT_THERE, AT_100, "changed"),
        (NoRecord.NOT_THERE, {"price": 200}, "already there"),
        (NoRecord.NOT_KNOWN, AT_100, "as seen"),
        (NoRecord.NOT_KNOWN, None, "as seen"),
        (NoRecord.NOT_KNOWN, {"price": 200}, "already there"),
    ],
    ids=[
        "the-same",
        "the-same-of-another-type",
        "a-field-not-sent-moved",
        "a-field-the-destination-does-not-say",
        "a-field-the-approver-was-not-shown",
        "a-masked-value",
        "a-value-partly-masked",
        "another-value",
        "emptied",
        "deleted-meanwhile",
        "made-already",
        "still-not-there",
        "added-meanwhile",
        "added-as-it-would-be",
        "nothing-was-known",
        "nothing-was-known-nor-is-there",
        "nothing-was-known-and-made-already",
    ],
)
def test_an_approved_value_is_compared_in_the_fields_it_sends(
    seen: Record | NoRecord, now: Record | None, since: Since
):
    assert since_approved(Piece("upsert", TO_200, seen), now) == since


@pytest.mark.parametrize(
    ("seen", "now", "since"),
    [
        (AT_100, AT_100, "as seen"),
        (AT_100, {**AT_100, "price": 150}, "as seen"),
        (AT_100, None, "already there"),
        (NoRecord.NOT_THERE, None, "already there"),
        (NoRecord.NOT_THERE, AT_100, "changed"),
    ],
    ids=["still-there", "it-sends-no-field", "gone-already", "never-there", "added-meanwhile"],
)
def test_an_approved_delete_is_compared_by_whether_the_record_is_there(
    seen: Record | NoRecord, now: Record | None, since: Since
):
    op: Op = "delete"

    assert since_approved(Piece(op, None, seen), now) == since


def test_an_approved_delete_carrying_the_records_last_content_goes_while_the_record_is_there():
    changed_there = {"price": Decimal("150.00"), "stock": 7}

    assert since_approved(Piece("delete", AT_100, AT_100), changed_there) == "as seen"


def test_a_record_that_sends_no_field_changes_nothing_that_is_there():
    assert since_approved(Piece("upsert", {}, AT_100), AT_100) == "as seen"


@pytest.mark.parametrize(
    ("seen", "now", "since"),
    [
        (AT_100, AT_100, "as seen"),
        (AT_100, {**AT_100, "stock": 3}, "changed"),
        ({"price": Decimal("100.00")}, AT_100, "changed"),
        (AT_100, {"price": Decimal("100.00")}, "changed"),
        ({**AT_100, "stock": MASK}, {**AT_100, "stock": 3}, "as seen"),
        (AT_100, {"price": Decimal("200.00")}, "already there"),
        (AT_100, {"price": Decimal("200.00"), "stock": None}, "already there"),
        (AT_100, {"price": Decimal("200.00"), "stock": 7}, "changed"),
    ],
    ids=[
        "the-same",
        "a-field-it-clears-moved",
        "a-field-it-clears-added",
        "a-field-it-clears-emptied",
        "a-masked-field-it-clears",
        "made-already",
        "made-already-the-field-empty",
        "its-field-there-and-another-not-cleared",
    ],
)
def test_an_approved_replacement_is_compared_in_every_field_it_writes_or_clears(
    seen: Record | NoRecord, now: Record | None, since: Since
):
    assert since_approved(Piece("upsert", TO_200, seen), now, clears_absent=True) == since
