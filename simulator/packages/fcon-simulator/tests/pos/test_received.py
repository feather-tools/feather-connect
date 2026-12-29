"""Tests of the items and prices a program sends POS 1, kept by material number (task 3.3).

Spec: pos-simulator, "Items and prices kept by material number".
"""

import pytest
from pos_calls import Program

from fcon_simulator.kit import SystemState

MASALA_TEA = {"material": "TEA-001", "name": "Masala tea", "unit": "PC"}
PRICE = {"material": "TEA-001", "amount": "120.00", "currency": "INR"}


def test_received_kinds_start_empty(pos: SystemState):
    assert (pos.received("items"), pos.received("prices")) == ([], [])


def test_an_item_sent_is_kept_and_answered(signed_in: Program, pos: SystemState):
    answer = signed_in.put("items/TEA-001", MASALA_TEA)

    assert (answer.status_code, answer.json()) == (200, {"item": MASALA_TEA})
    assert pos.received("items") == [MASALA_TEA]


def test_a_new_price_replaces_the_old_one(signed_in: Program, pos: SystemState):
    signed_in.put("prices/TEA-001", PRICE)
    answer = signed_in.put("prices/TEA-001", {**PRICE, "amount": 135})

    assert (answer.status_code, answer.json()) == (200, {"price": {**PRICE, "amount": "135.00"}})
    assert pos.received("prices") == [{**PRICE, "amount": "135.00"}]


def test_the_material_may_be_left_to_the_address(signed_in: Program, pos: SystemState):
    signed_in.put("items/TEA-001", {"name": "Masala tea", "unit": "PC"})

    assert pos.received("items") == [MASALA_TEA]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("items/TEA-001", {**MASALA_TEA, "material": "TEA-002"}),
        ("items/TEA-001", {"material": "TEA-001", "unit": "PC"}),
        ("items/TEA-001", {**MASALA_TEA, "colour": "red"}),
        ("prices/TEA-001", {**PRICE, "amount": "dear"}),
        ("prices/TEA-001", "120.00"),
    ],
    ids=["another material", "no name", "unknown field", "amount not a number", "not an object"],
)
def test_a_value_it_cannot_keep_is_refused(signed_in: Program, pos: SystemState, path: str, body: object):
    answer = signed_in.put(path, body)

    assert answer.status_code == 422
    assert answer.json()["error"]
    assert (pos.received("items"), pos.received("prices")) == ([], [])


def test_an_item_needs_an_access_token(program: Program, pos: SystemState):
    assert program.put("items/TEA-001", MASALA_TEA).status_code == 401
    assert pos.received("items") == []
