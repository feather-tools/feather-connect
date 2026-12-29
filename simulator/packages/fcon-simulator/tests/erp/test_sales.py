"""Tests of the sales a program posts to ERP 1 (task 3.2).

Spec: erp-simulator, "A sale is posted with its lines", "A sale naming a material ERP 1 doesn't hold is refused".
"""

import pytest
from erp_calls import Program, sale

from fcon_simulator.erp import sales as sales_module
from fcon_simulator.kit import SystemState

B_0001 = sale("B-0001", ("TEA-001", 2, "120.00"), ("FG-1002", 1, "129.00"))
LINE_1 = {"line": 1, "material": "TEA-001", "quantity": 1, "price": "120.00", "amount": "120.00"}


def test_a_sale_is_answered_with_its_lines(signed_in: Program):
    answer = signed_in.put("sales/B-0001", B_0001)

    assert answer.status_code == 200
    assert answer.json()["sale"]["total"] == "369.00"
    assert [line["material"] for line in answer.json()["sale"]["lines"]] == ["TEA-001", "FG-1002"]


def test_a_sale_posted_twice_is_one_sale(signed_in: Program, state: SystemState):
    signed_in.put("sales/B-0001", B_0001)
    signed_in.put("sales/B-0001", B_0001)

    assert state.received("sales") == [
        {"bill": "B-0001", "sold_at": "2027-01-31T09:15:00Z", "currency": "INR", "total": "369.00", "lines": 2}
    ]


def test_a_sale_posted_twice_keeps_its_lines_once(signed_in: Program, state: SystemState):
    signed_in.put("sales/B-0001", B_0001)
    signed_in.put("sales/B-0001", B_0001)

    assert state.received("sale-lines") == [
        {
            "line_id": "B-0001-1",
            "bill": "B-0001",
            "line": 1,
            "material": "TEA-001",
            "quantity": 2,
            "price": "120.00",
            "amount": "240.00",
        },
        {
            "line_id": "B-0001-2",
            "bill": "B-0001",
            "line": 2,
            "material": "FG-1002",
            "quantity": 1,
            "price": "129.00",
            "amount": "129.00",
        },
    ]


def test_a_sale_posted_again_with_fewer_lines_keeps_only_those(signed_in: Program, state: SystemState):
    signed_in.put("sales/B-0001", B_0001)
    signed_in.put("sales/B-0001", sale("B-0001", ("TEA-002", 3, "110.00")))

    assert [(line["line_id"], line["material"]) for line in state.received("sale-lines")] == [("B-0001-1", "TEA-002")]


def test_a_sale_without_room_for_its_lines_is_refused_whole(
    signed_in: Program, state: SystemState, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(sales_module, "MAX_ENTRIES", 2)
    signed_in.put("sales/B-0001", B_0001)

    answer = signed_in.put("sales/B-0002", sale("B-0002", ("TEA-001", 1, "120.00")))

    assert (answer.status_code, [entry["bill"] for entry in state.received("sales")]) == (422, ["B-0001"])


def test_a_sale_naming_a_material_erp_1_does_not_hold_is_refused(signed_in: Program, state: SystemState):
    answer = signed_in.put("sales/B-0009", sale("B-0009", ("TEA-001", 1, "120.00"), ("TEA-999", 1, "50.00")))

    assert (answer.status_code, answer.json()) == (422, {"error": 'ERP 1 holds no material "TEA-999".'})
    assert state.received("sales") == []


def test_a_sale_needs_a_token(program: Program, state: SystemState):
    assert program.put("sales/B-0001", B_0001).status_code == 401
    assert state.received("sales") == []


@pytest.mark.parametrize(
    "body",
    [
        {**B_0001, "bill": "B-0002"},
        {key: value for key, value in B_0001.items() if key != "total"},
        {**B_0001, "total": "a lot"},
        {**B_0001, "sold_at": "today"},
        {**B_0001, "colour": "red"},
        {**B_0001, "lines": []},
        {**B_0001, "lines": "two"},
        {**B_0001, "lines": ["one"]},
        sale("B-0001", ("TEA-001", 0, "120.00")),
        {**B_0001, "lines": [{"line": 1, "material": "TEA-001", "quantity": 1, "price": "free", "amount": "1.00"}]},
        {**B_0001, "lines": [LINE_1, LINE_1]},
        [],
    ],
    ids=[
        "another bill",
        "no total",
        "total not a number",
        "sold_at not a time",
        "unknown field",
        "no lines",
        "lines not a list",
        "line not an object",
        "quantity nought",
        "price not a number",
        "line number twice",
        "not an object",
    ],
)
def test_a_sale_it_cannot_take_is_refused_whole(signed_in: Program, state: SystemState, body: object):
    answer = signed_in.put("sales/B-0001", body)

    assert answer.status_code == 422
    assert answer.json()["error"]
    assert state.received("sales") == []
