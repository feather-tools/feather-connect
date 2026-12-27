"""Tests of what ERP 1 keeps of a posting for a program to find it again (sap-s4-cpi-writes, design decision 9).

A goods movement takes a reference document (`ReferenceDocument`, at most 16 characters); a sales
order's item takes its pricing conditions (`to_PricingElement`), kept as entries ERP 1 was sent
and served with the item when a read expands `to_Item/to_PricingElement`; documents are found by
their reference through the write iFlow. Spec: erp-simulator, "A posted document is found by its
reference" and "A sales order item keeps the price it was posted with".
"""

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from erp_calls import MATERIAL_DOCUMENTS_PATH, SALES_ORDERS_PATH, WRITE
from fastapi.testclient import TestClient
from shop_system import Clock
from test_postings import DOCUMENTS, ORDERS, Program, assert_nothing_kept, goods_issue, order, order_item, refusal

from fcon_simulator.erp import erp_system
from fcon_simulator.kit import SystemState
from fcon_simulator.store import Store

PPR0 = {"ConditionType": "PPR0", "ConditionRateValue": "340.00", "ConditionCurrency": "INR"}


@pytest.fixture
def program(client: TestClient) -> Program:
    return Program(client)


def priced(*conditions: dict[str, object]) -> dict[str, object]:
    """2 PC of FG-1001 with `conditions` (else 340.00 rupees by PPR0)."""
    return {**order_item(), "to_PricingElement": list(conditions) or [PPR0]}


def read_through_write(program: Program, path: str, **params: str) -> Any:
    return program.client.get(WRITE + path, params=params, headers=program.signed_in)


# -- a goods movement's reference document ---------------------------------------------


def test_a_goods_movement_keeps_its_reference_document(program: Program, state: SystemState):
    program.post(DOCUMENTS, goods_issue(ReferenceDocument="INV-000001"))

    assert state.entry("material-documents", "4900000001")["ReferenceDocument"] == "INV-000001"


def test_a_goods_movement_without_a_reference_document_has_none(program: Program, state: SystemState):
    program.post(DOCUMENTS, goods_issue())

    assert state.entry("material-documents", "4900000001")["ReferenceDocument"] == ""


def test_a_reference_document_beyond_16_characters_is_refused(program: Program, state: SystemState):
    answer = program.post(DOCUMENTS, goods_issue(ReferenceDocument="INV-0000000000001"))

    assert refusal(answer) == (400, "ReferenceDocument must be 1 to 16 characters, not 'INV-0000000000001'.")
    assert_nothing_kept(state)


# -- found by reference through the write iFlow ----------------------------------------


def test_a_sales_order_is_found_by_its_customer_reference_through_the_write_iflow(program: Program):
    program.post(ORDERS, order(PurchaseOrderByCustomer="INV-000002"))
    program.post(ORDERS, order(PurchaseOrderByCustomer="INV-000001"))

    answer = read_through_write(
        program, SALES_ORDERS_PATH, **{"$filter": "PurchaseOrderByCustomer eq 'INV-000001'", "$top": "2"}
    )

    assert [found["SalesOrder"] for found in answer.json()["d"]["results"]] == ["1000000002"]


def test_a_material_document_is_found_by_its_reference_document_through_the_write_iflow(program: Program):
    program.post(DOCUMENTS, goods_issue(ReferenceDocument="INV-000001"))

    answer = read_through_write(program, MATERIAL_DOCUMENTS_PATH, **{"$filter": "ReferenceDocument eq 'INV-000001'"})

    found = answer.json()["d"]["results"]
    assert [(one["MaterialDocumentYear"], one["MaterialDocument"]) for one in found] == [("2027", "4900000001")]


# -- a sales order item's prices -------------------------------------------------------


def test_an_items_pricing_conditions_are_kept_as_entries_sent(program: Program, state: SystemState):
    answer = program.post(ORDERS, order(priced(), order_item("FG-1002")))

    assert answer.status_code == 201, answer.text
    assert state.received("sales-order-item-prices") == [
        {
            "number": 1,
            "SalesOrder": "1000000001",
            "SalesOrderItem": "10",
            "PricingProcedureCounter": "1",
            "ConditionType": "PPR0",
            "ConditionRateValue": "340.00",
            "ConditionCurrency": "INR",
        }
    ]


def test_an_items_prices_are_read_with_it_when_expanded(program: Program):
    program.post(ORDERS, order(priced()))

    answer = program.read(SALES_ORDERS_PATH + "('1000000001')", **{"$expand": "to_Item,to_Item/to_PricingElement"})

    item = answer.json()["d"]["to_Item"]["results"][0]
    prices = item["to_PricingElement"]["results"]
    assert [(one["ConditionType"], one["ConditionRateValue"], one["ConditionCurrency"]) for one in prices] == [
        ("PPR0", "340.00", "INR")
    ]
    assert prices[0]["__metadata"]["type"] == "API_SALES_ORDER_SRV.A_SalesOrderItemPrElementType"


def test_an_items_prices_are_read_without_naming_the_items_alone(program: Program):
    program.post(ORDERS, order(priced()))

    answer = program.read(SALES_ORDERS_PATH, **{"$expand": "to_Item/to_PricingElement"})

    item = answer.json()["d"]["results"][0]["to_Item"]["results"][0]
    assert item["to_PricingElement"]["results"][0]["ConditionRateValue"] == "340.00"


def test_an_item_is_read_without_its_prices_unless_they_are_expanded(program: Program):
    program.post(ORDERS, order(priced()))

    answer = program.read(SALES_ORDERS_PATH + "('1000000001')", **{"$expand": "to_Item"})

    assert "to_PricingElement" not in answer.json()["d"]["to_Item"]["results"][0]


@pytest.mark.parametrize(
    ("item", "says"),
    [
        ({**order_item(), "to_PricingElement": "PPR0"}, "Each item's to_PricingElement must be a list of JSON objects."),
        ({**order_item(), "to_PricingElement": ["PPR0"]}, "Each item's to_PricingElement must be a list of JSON objects."),
        (priced({**PPR0, "ConditionAmount": "1"}), "A_SalesOrderItemPrElement has no property 'ConditionAmount'."),
        (priced({**PPR0, "ConditionType": "PPR00"}), "ConditionType must be 1 to 4 characters, not 'PPR00'."),
        (priced({**PPR0, "ConditionRateValue": "lots"}), "ConditionRateValue must be a number with at most 2 decimal places, not 'lots'."),
        (priced({**PPR0, "ConditionRateValue": "340.001"}), "ConditionRateValue must be a number with at most 2 decimal places, not '340.001'."),
        (priced({**PPR0, "ConditionRateValue": 10**10}), "ConditionRateValue must be a number with at most 2 decimal places, not 10000000000."),
        (priced({**PPR0, "ConditionRateValue": None}), "ConditionRateValue is required."),
        (priced({**PPR0, "ConditionCurrency": "rupees"}), "ConditionCurrency must be a currency code of three capital letters, such as INR."),
    ],
    ids=["not-a-list", "not-objects", "unknown-property", "type-too-long", "rate-not-a-number", "rate-3-places",
         "rate-too-large", "no-rate", "currency"],
)  # fmt: skip
def test_a_pricing_condition_it_cannot_take_refuses_the_sales_order_whole(
    program: Program, state: SystemState, item: dict[str, object], says: str
):
    answer = program.post(ORDERS, order(item))

    assert refusal(answer) == (400, says)
    assert_nothing_kept(state)
    assert state.received("sales-order-item-prices") == []


# -- a posting whole, its items' prices included (simulator-fixes, design decision 5) ---


class StopsAtAnItemsPrice(Store):
    """A state file whose writing stops at an item's first price, as when the simulator stops half way."""

    def put_received(self, system: str, kind: str, key: str, values: Mapping[str, object]) -> None:
        if kind == "sales-order-item-prices":
            raise RuntimeError("stopped half way")
        super().put_received(system, kind, key, values)


def test_a_posting_stopped_at_an_items_price_leaves_nothing_of_it_in_the_state_file(clock: Clock, tmp_path: Path):
    store = StopsAtAnItemsPrice(str(tmp_path / "simulator.sqlite3"))
    before = SystemState(erp_system({}), clock=clock, store=store)
    with TestClient(before.system.app(before)) as client, pytest.raises(RuntimeError):
        Program(client).post(ORDERS, order(priced()))

    after = SystemState(erp_system({}), clock=clock, store=store)
    store.close()

    assert_nothing_kept(after)
    assert after.received("sales-order-item-prices") == []
