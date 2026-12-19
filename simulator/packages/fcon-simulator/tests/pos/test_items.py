"""Tests of the items and prices POS 1 is sent (design decisions 4 and 5).

An item created or changed is kept as an item POS 1 was sent, and each change of its rate as a
price; an item with a value POS 1 cannot use is refused alone and not kept; `record-refused`
refuses item calls on purpose. Spec: pos-simulator, "A price change is kept as a price POS 1 was
sent", "An item with an invalid value is refused alone", "Items refused on purpose".
"""

from typing import Any

import pytest
from pos_calls import Program

from fcon_simulator.kit import Setting, SystemState
from fcon_simulator.pos.items import ITEMS_SENT, PRICES_SENT

MASALA_TEA = {"name": "Masala tea", "sku": "TEA-001", "rate": 120.0}
GINGER_TEA = {"name": "Ginger tea", "sku": "TEA-002", "rate": 30.0}
FIRST_ITEM_ID = "460000000100001"


def create(program: Program, item: dict[str, Any]) -> Any:
    return program.call("POST", "items", body=item)


def refusal(field: str) -> tuple[int, dict[str, object]]:
    return 400, {"code": 1001, "message": f"{field} is invalid"}


def test_a_created_item_is_answered_with_its_new_item_id(signed_in: Program):
    answer = create(signed_in, MASALA_TEA)

    assert (answer.status_code, answer.json()) == (
        201,
        {
            "code": 0,
            "message": "The item has been added.",
            "item": {**MASALA_TEA, "item_id": FIRST_ITEM_ID, "description": "", "unit": ""},
        },
    )


def test_each_item_created_gets_an_item_id_of_its_own(signed_in: Program):
    ids = [create(signed_in, item).json()["item"]["item_id"] for item in (MASALA_TEA, GINGER_TEA)]

    assert ids == [FIRST_ITEM_ID, "460000000100002"]


def test_a_created_item_is_kept_as_an_item_pos_1_was_sent(signed_in: Program, pos: SystemState):
    create(signed_in, {**MASALA_TEA, "description": "With cardamom", "unit": "cup"})

    assert pos.received("items") == [
        {
            "number": 1,
            "item_id": FIRST_ITEM_ID,
            "name": "Masala tea",
            "sku": "TEA-001",
            "rate": "120.00",
            "description": "With cardamom",
            "unit": "cup",
        }
    ]


def test_creating_an_item_sends_no_price(signed_in: Program, pos: SystemState):
    create(signed_in, MASALA_TEA)

    assert pos.received("prices") == []


def test_a_change_of_rate_is_kept_as_a_price_beside_the_changed_item(signed_in: Program, pos: SystemState):
    create(signed_in, MASALA_TEA)

    answer = signed_in.call("PUT", f"items/{FIRST_ITEM_ID}", body={"rate": 135.0})

    assert (answer.status_code, answer.json()["message"], answer.json()["item"]["rate"]) == (
        200,
        "Item information has been updated.",
        135.0,
    )
    assert pos.received("prices") == [{"number": 1, "item_id": FIRST_ITEM_ID, "sku": "TEA-001", "rate": "135.00"}]
    assert [(item["number"], item["rate"]) for item in pos.received("items")] == [(1, "120.00"), (2, "135.00")]


def test_a_change_without_a_rate_sends_no_price(signed_in: Program, pos: SystemState):
    create(signed_in, MASALA_TEA)

    signed_in.call("PUT", f"items/{FIRST_ITEM_ID}", body={"name": "Masala chai"})

    assert (pos.received("prices"), pos.received("items")[-1]["name"]) == ([], "Masala chai")


def test_a_change_of_an_unknown_item_is_refused(signed_in: Program):
    answer = signed_in.call("PUT", "items/460000000199999", body={"rate": 135.0})

    assert (answer.status_code, answer.json()) == (404, {"code": 1002, "message": "Item does not exist."})


@pytest.mark.parametrize(
    ("item", "field"),
    [
        ({"sku": "TEA-002", "rate": 30.0}, "name"),
        ({**GINGER_TEA, "name": "  "}, "name"),
        ({**GINGER_TEA, "name": 7}, "name"),
        ({**GINGER_TEA, "name": "x" * 201}, "name"),
        ({"name": "Ginger tea", "rate": 30.0}, "sku"),
        ({"name": "Ginger tea", "sku": "TEA-002"}, "rate"),
        ({**GINGER_TEA, "rate": -5.0}, "rate"),
        ({**GINGER_TEA, "rate": 1.234}, "rate"),
        ({**GINGER_TEA, "rate": "thirty"}, "rate"),
        ({**GINGER_TEA, "rate": True}, "rate"),
        ({**GINGER_TEA, "rate": None}, "rate"),
        ({**GINGER_TEA, "rate": 1e15}, "rate"),
        ({**GINGER_TEA, "rate": "NaN"}, "rate"),
        ({**GINGER_TEA, "rate": "3e1"}, "rate"),
        ({**GINGER_TEA, "rate": "3_0"}, "rate"),
        ({**GINGER_TEA, "rate": " 30"}, "rate"),
        ({**GINGER_TEA, "rate": "+30"}, "rate"),
        ({**GINGER_TEA, "rate": "30."}, "rate"),
        ({**GINGER_TEA, "rate": "\u0663\u0660"}, "rate"),
        ({**GINGER_TEA, "description": 7}, "description"),
        ({**GINGER_TEA, "unit": "u" * 201}, "unit"),
    ],
    ids=[
        "no-name",
        "blank-name",
        "name-not-text",
        "name-too-long",
        "no-sku",
        "no-rate",
        "negative-rate",
        "rate-of-three-places",
        "rate-not-a-number",
        "rate-true",
        "rate-null",
        "rate-too-large",
        "rate-not-finite",
        "rate-with-an-exponent",
        "rate-with-an-underscore",
        "rate-with-a-space",
        "rate-with-a-plus",
        "rate-ending-in-a-point",
        "rate-in-other-digits",
        "description-not-text",
        "unit-too-long",
    ],
)
def test_an_item_with_a_value_pos_1_cannot_use_is_refused_and_not_kept(
    signed_in: Program, pos: SystemState, item: dict[str, Any], field: str
):
    answer = create(signed_in, item)

    assert ((answer.status_code, answer.json()), pos.received("items")) == (refusal(field), [])


@pytest.mark.parametrize("rate", [-0.0, "-0", "-0.00"])
def test_a_rate_of_minus_zero_is_kept_as_zero(signed_in: Program, pos: SystemState, rate: object):
    answer = create(signed_in, {**GINGER_TEA, "rate": rate})

    assert (answer.status_code, [item["rate"] for item in pos.received("items")]) == (201, ["0.00"])


def test_a_refused_item_leaves_the_other_items_of_the_delivery_kept(signed_in: Program, pos: SystemState):
    create(signed_in, MASALA_TEA)
    create(signed_in, {**GINGER_TEA, "rate": -5.0})

    assert [item["name"] for item in pos.received("items")] == ["Masala tea"]


def test_an_item_with_the_sku_of_another_is_refused(signed_in: Program, pos: SystemState):
    create(signed_in, MASALA_TEA)

    answer = create(signed_in, {**GINGER_TEA, "sku": "TEA-001"})

    assert (answer.status_code, answer.json()) == (
        400,
        {"code": 1001, "message": "An item with this SKU already exists."},
    )
    assert len(pos.received("items")) == 1


def test_a_change_to_the_sku_of_another_item_is_refused(signed_in: Program):
    create(signed_in, MASALA_TEA)
    second = create(signed_in, GINGER_TEA).json()["item"]["item_id"]

    answer = signed_in.call("PUT", f"items/{second}", body={"sku": "TEA-001"})

    assert answer.json()["message"] == "An item with this SKU already exists."


def test_a_change_that_keeps_an_items_own_sku_is_taken(signed_in: Program):
    create(signed_in, MASALA_TEA)

    answer = signed_in.call("PUT", f"items/{FIRST_ITEM_ID}", body={"sku": "TEA-001", "rate": 125.0})

    assert answer.status_code == 200


def test_a_change_with_a_value_pos_1_cannot_use_is_refused_and_not_kept(signed_in: Program, pos: SystemState):
    create(signed_in, MASALA_TEA)

    answer = signed_in.call("PUT", f"items/{FIRST_ITEM_ID}", body={"rate": -1})

    assert ((answer.status_code, answer.json()), len(pos.received("items"))) == (refusal("rate"), 1)


@pytest.mark.parametrize("body", [b"not json", b"[1, 2]"], ids=["not-json", "not-an-object"])
def test_a_body_pos_1_cannot_read_is_refused(signed_in: Program, body: bytes):
    headers = {"Authorization": f"Zoho-oauthtoken {signed_in.access_token}", "Content-Type": "application/json"}

    answer = signed_in.client.post("/api/v1/items", params={"organization_id": "60001"}, content=body, headers=headers)

    assert (answer.status_code, answer.json()) == refusal("JSONString")


def test_an_item_call_without_an_access_token_is_not_authorized(program: Program):
    assert create(program, MASALA_TEA).status_code == 401


def test_while_items_are_refused_on_purpose_an_item_is_refused_and_not_kept(signed_in: Program, pos: SystemState):
    pos.set_scenario("record-refused", Setting(on=True))

    answer = create(signed_in, MASALA_TEA)

    assert ((answer.status_code, answer.json()), pos.received("items")) == (refusal("name"), [])


def test_while_items_are_refused_on_purpose_a_change_is_refused(signed_in: Program, pos: SystemState):
    create(signed_in, MASALA_TEA)
    pos.set_scenario("record-refused", Setting(on=True))

    answer = signed_in.call("PUT", f"items/{FIRST_ITEM_ID}", body={"rate": 135.0})

    assert ((answer.status_code, answer.json()), pos.received("prices")) == (refusal("name"), [])


def test_items_refused_on_purpose_leave_the_sign_in_and_the_invoices_answered(program: Program, pos: SystemState):
    pos.set_scenario("record-refused", Setting(on=True))
    program.sign_in()

    assert program.invoices().status_code == 200


def test_pos_record_refused_scenario_is_listed_with_its_label(pos: SystemState):
    labels = {scenario.name: scenario.label for scenario in pos.scenarios}

    assert labels["record-refused"] == "Record refused (validation)"


def test_what_pos_1_was_sent_is_shown_under_its_name_sku_and_rate():
    assert ([field.label for field in ITEMS_SENT.fields], [field.label for field in PRICES_SENT.fields]) == (
        ["No.", "Item ID", "Name", "SKU", "Rate", "Description", "Unit"],
        ["No.", "Item ID", "SKU", "Rate"],
    )


def test_an_item_sent_when_what_was_sent_is_full_is_refused_in_pos_format(signed_in: Program, pos: SystemState):
    for number in range(1, 10_001):
        pos.receive("items", {"number": number, "item_id": str(number), "name": "Tea", "sku": f"T-{number}",
                                "rate": "1.00", "description": "", "unit": ""})  # fmt: skip

    answer = create(signed_in, MASALA_TEA)

    assert (answer.status_code, answer.json()["code"], "detail" in answer.json()) == (400, 1001, False)
