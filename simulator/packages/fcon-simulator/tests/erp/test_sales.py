"""Tests of the sales a program posts to ERP 1 (task 3.2).

Spec: erp-simulator, "A sale is posted with its lines", "A sale naming a material ERP 1 doesn't hold is refused".
"""

import pytest
from erp_calls import Program, sale

from fcon_simulator.kit import SystemState

B_0001 = sale("B-0001", ("TEA-001", 2, "120.00"), ("FG-1002", 1, "129.00"))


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
        "not an object",
    ],
)
def test_a_sale_it_cannot_take_is_refused_whole(signed_in: Program, state: SystemState, body: object):
    answer = signed_in.put("sales/B-0001", body)

    assert answer.status_code == 422
    assert answer.json()["error"]
    assert state.received("sales") == []
