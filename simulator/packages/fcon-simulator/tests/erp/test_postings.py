"""Tests of the documents a program posts through the write iFlow (design decision 10, A9, A10).

A POST of a sales order or a material document with its items (a deep insert), with the security
token: 201 with the document numbered in its posting range, its items numbered, `Location` and
`ETag`; the header kept as an entry ERP 1 serves, each item as one it was sent. Every property
checked, an unknown material or a unit but the base unit refused, all 400 with nothing kept;
without the token 403. Read back through the read iFlow with `$expand`. Spec: erp-simulator,
"A sale posted as a sales order" and the requirements after it.
"""

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from erp_calls import MATERIAL_DOCUMENTS_PATH, READ, SALES_ORDERS_PATH, WRITE, sign_in
from fastapi.testclient import TestClient
from shop_system import Clock

from fcon_simulator.erp import erp_system
from fcon_simulator.erp.postings import MAX_ITEMS
from fcon_simulator.kit import Setting, SystemState
from fcon_simulator.store import Store

ORDERS = WRITE + SALES_ORDERS_PATH
DOCUMENTS = WRITE + MATERIAL_DOCUMENTS_PATH
START_DAY_MS = 1801353600000  # 2027-01-31 at midnight UTC, the clock's day
SALES_AREA = {
    "SalesOrderType": "OR",
    "SalesOrganization": "1010",
    "DistributionChannel": "10",
    "OrganizationDivision": "00",
    "SoldToParty": "10100001",
}


def order(*items: dict[str, object], **header: object) -> dict[str, object]:
    """A sales order's body: the sales area, ordered as INV-000001, with `items` (else 2 PC of FG-1001)."""
    lines = list(items) or [order_item()]
    return {**SALES_AREA, "PurchaseOrderByCustomer": "INV-000001", "to_Item": lines, **header}


def order_item(material: str = "FG-1001", quantity: object = "2", unit: str = "PC") -> dict[str, object]:
    return {"Material": material, "RequestedQuantity": quantity, "RequestedQuantityUnit": unit}


def goods_issue(*items: dict[str, object], **header: object) -> dict[str, object]:
    """A material document's body: a goods issue (03) with `items` (else 2 PC of FG-1001 from 1010/101A)."""
    return {"GoodsMovementCode": "03", "to_MaterialDocumentItem": list(items) or [issue_item()], **header}


def issue_item(material: str = "FG-1001", quantity: object = "2", **changes: object) -> dict[str, object]:
    return {
        "Material": material,
        "Plant": "1010",
        "StorageLocation": "101A",
        "GoodsMovementType": "251",
        "QuantityInEntryUnit": quantity,
        "EntryUnit": "PC",
        **changes,
    }


class Program:
    """A program signed in to ERP 1 with the security token it fetched, posting as a connector does."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.signed_in = sign_in(client)
        fetched = client.get(ORDERS, params={"$top": "0"}, headers={**self.signed_in, "X-CSRF-Token": "Fetch"})
        self.token = fetched.headers["x-csrf-token"]

    def post(self, path: str, body: object, token: str | bool = True):
        """POST `body` with the token fetched (True), none (False) or the token given."""
        headers = dict(self.signed_in)
        if token is not False:
            headers["X-CSRF-Token"] = self.token if token is True else str(token)
        return self.client.post(path, json=body, headers=headers)

    def read(self, path: str, **params: str):
        return self.client.get(READ + path, params=params, headers=self.signed_in)


@pytest.fixture
def program(client: TestClient) -> Program:
    return Program(client)


def refusal(answer: Any) -> tuple[int, str]:
    return answer.status_code, answer.json()["error"]["message"]["value"]


def assert_nothing_kept(state: SystemState) -> None:
    assert state.entries("sales-orders") == state.entries("material-documents") == []
    assert state.received("sales-order-items") == state.received("material-document-items") == []


# -- a sales order ---------------------------------------------------------------------


def test_a_sales_order_posted_is_numbered_and_answered_with_its_items(program: Program):
    answer = program.post(ORDERS, order(order_item(), order_item("FG-1005", 1)))

    assert answer.status_code == 201, answer.text
    body = answer.json()["d"]
    base = "http://testserver/http/fcon/write/sap/opu/odata/sap/API_SALES_ORDER_SRV/"
    assert body["__metadata"] == {
        "uri": base + "A_SalesOrder('1000000001')",
        "type": "API_SALES_ORDER_SRV.A_SalesOrderType",
        "etag": answer.headers["etag"],
    }
    assert answer.headers["location"] == base + "A_SalesOrder('1000000001')"
    assert {name: body[name] for name in ("SalesOrder", "PurchaseOrderByCustomer", "SalesOrderDate")} == {
        "SalesOrder": "1000000001",
        "PurchaseOrderByCustomer": "INV-000001",
        "SalesOrderDate": f"/Date({START_DAY_MS})/",
    }
    assert body["to_Item"]["results"] == [
        {
            "__metadata": {
                "uri": base + "A_SalesOrderItem(SalesOrder='1000000001',SalesOrderItem='10')",
                "type": "API_SALES_ORDER_SRV.A_SalesOrderItemType",
            },
            "SalesOrder": "1000000001",
            "SalesOrderItem": "10",
            "Material": "FG-1001",
            "RequestedQuantity": "2.000",
            "RequestedQuantityUnit": "PC",
        },
        {
            "__metadata": {
                "uri": base + "A_SalesOrderItem(SalesOrder='1000000001',SalesOrderItem='20')",
                "type": "API_SALES_ORDER_SRV.A_SalesOrderItemType",
            },
            "SalesOrder": "1000000001",
            "SalesOrderItem": "20",
            "Material": "FG-1005",
            "RequestedQuantity": "1.000",
            "RequestedQuantityUnit": "PC",
        },
    ]


def test_a_sales_order_is_kept_as_an_entry_and_its_items_as_entries_sent(program: Program, state: SystemState):
    program.post(ORDERS, order(order_item(quantity=2.5)))

    assert state.entries("sales-orders") == [
        {
            **SALES_AREA,
            "SalesOrder": "1000000001",
            "PurchaseOrderByCustomer": "INV-000001",
            "SalesOrderDate": "2027-01-31",
        }
    ]
    assert state.received("sales-order-items") == [
        {
            "number": 1,
            "SalesOrder": "1000000001",
            "SalesOrderItem": "10",
            "Material": "FG-1001",
            "RequestedQuantity": "2.500",
            "RequestedQuantityUnit": "PC",
        }
    ]


def test_the_next_sales_order_takes_the_next_number_and_its_items_the_next_entries(
    program: Program, state: SystemState
):
    program.post(ORDERS, order())
    answer = program.post(ORDERS, order(order_item(), order_item("FG-1002")))

    assert answer.json()["d"]["SalesOrder"] == "1000000002"
    assert [item["number"] for item in state.received("sales-order-items")] == [1, 2, 3]


def test_a_deleted_sales_orders_number_is_not_given_again_while_its_items_are_kept(
    program: Program, state: SystemState
):
    program.post(ORDERS, order())
    state.delete("sales-orders", "1000000001")

    assert program.post(ORDERS, order()).json()["d"]["SalesOrder"] == "1000000002"


def test_a_sales_order_may_name_its_date_and_send_its_items_as_results(program: Program, state: SystemState):
    answer = program.post(
        ORDERS, {**order(), "SalesOrderDate": "/Date(1801440000000)/", "to_Item": {"results": [order_item()]}}
    )

    assert answer.status_code == 201, answer.text
    assert state.entry("sales-orders", "1000000001")["SalesOrderDate"] == "2027-02-01"


def test_a_sales_order_numbers_past_one_a_person_added_in_its_range(program: Program, state: SystemState):
    state.add("sales-orders", {**state_order(), "SalesOrder": "1000000041"})
    state.add("sales-orders", {**state_order(), "SalesOrder": "ORDER-A"})

    assert program.post(ORDERS, order()).json()["d"]["SalesOrder"] == "1000000042"


def state_order() -> dict[str, object]:
    return {**SALES_AREA, "PurchaseOrderByCustomer": "BY-HAND", "SalesOrderDate": "2027-01-31"}


# -- a material document ---------------------------------------------------------------


def test_a_goods_issue_posted_is_a_material_document_of_the_posting_dates_year(program: Program, state: SystemState):
    answer = program.post(DOCUMENTS, goods_issue(issue_item(), issue_item("FG-1004", "1.5"), PostingDate="2027-12-31"))

    assert answer.status_code == 201, answer.text
    body = answer.json()["d"]
    base = "http://testserver/http/fcon/write/sap/opu/odata/sap/API_MATERIAL_DOCUMENT_SRV/"
    uri = base + "A_MaterialDocumentHeader(MaterialDocumentYear='2027',MaterialDocument='4900000001')"
    assert (body["__metadata"]["uri"], answer.headers["location"]) == (uri, uri)
    assert (body["MaterialDocument"], body["MaterialDocumentYear"], body["GoodsMovementCode"]) == (
        "4900000001",
        "2027",
        "03",
    )
    items = body["to_MaterialDocumentItem"]["results"]
    assert [(item["MaterialDocumentItem"], item["QuantityInEntryUnit"]) for item in items] == [
        ("1", "2.000"),
        ("2", "1.500"),
    ]
    assert items[0]["__metadata"]["uri"] == base + (
        "A_MaterialDocumentItem(MaterialDocumentYear='2027',MaterialDocument='4900000001',MaterialDocumentItem='1')"
    )
    assert state.received("material-document-items")[1] == {
        "number": 2,
        "MaterialDocumentYear": "2027",
        "MaterialDocument": "4900000001",
        "MaterialDocumentItem": "2",
        "Material": "FG-1004",
        "Plant": "1010",
        "StorageLocation": "101A",
        "GoodsMovementType": "251",
        "QuantityInEntryUnit": "1.500",
        "EntryUnit": "PC",
    }


def test_a_goods_issue_without_a_posting_date_is_posted_today(program: Program, state: SystemState):
    program.post(DOCUMENTS, goods_issue())

    assert state.entry("material-documents", "4900000001") == {
        "MaterialDocument": "4900000001",
        "MaterialDocumentYear": "2027",
        "GoodsMovementCode": "03",
        "PostingDate": "2027-01-31",
        "ReferenceDocument": "",
    }


# -- refused, with nothing kept --------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "says"),
    [
        ([order()], "The body must be a JSON object."),
        (order(SalesOrder="1000000009"), "SalesOrder is given by ERP 1: leave it out of the A_SalesOrder."),
        (order(TotalNetAmount="10.00"), "A_SalesOrder has no property 'TotalNetAmount'."),
        ({**order(), "SoldToParty": None}, "SoldToParty is required."),
        ({key: value for key, value in order().items() if key != "SalesOrderType"}, "SalesOrderType is required."),
        (order(SoldToParty=10100001), "SoldToParty must be text, not 10100001."),
        (order(SoldToParty="  "), "SoldToParty must be 1 to 10 characters, not '  '."),
        (order(PurchaseOrderByCustomer="X" * 36), f"PurchaseOrderByCustomer must be 1 to 35 characters, not {'X' * 36!r}."),
        (order(SalesOrderDate="tomorrow"), "SalesOrderDate must be a date such as /Date(1801440000000)/, not 'tomorrow'."),
        (order(SalesOrderDate="/Date(999999999999999)/"), "SalesOrderDate must be a date from the year 1 to 9999, not '/Date(999999999999999)/'."),
        ({**order(), "to_Item": []}, "A document needs its items in to_Item: one at least."),
        ({**order(), "to_Item": {"results": "none"}}, "A document needs its items in to_Item: one at least."),
        ({key: value for key, value in order().items() if key != "to_Item"}, "A document needs its items in to_Item: one at least."),
        ({**order(), "to_Item": [order_item()] * (MAX_ITEMS + 1)}, f"A document holds at most {MAX_ITEMS} items, not {MAX_ITEMS + 1}."),
        ({**order(), "to_Item": [order_item(), "FG-1002"]}, "Each item in to_Item must be a JSON object."),
        (order({**order_item(), "SalesOrderItem": "10"}), "SalesOrderItem is given by ERP 1: leave it out of the A_SalesOrderItem."),
        (order({**order_item(), "NetAmount": "1"}), "A_SalesOrderItem has no property 'NetAmount'."),
        (order({"Material": "FG-1001", "RequestedQuantityUnit": "PC"}), "RequestedQuantity is required."),
        (order(order_item(unit="PIECE")), "RequestedQuantityUnit must be 1 to 3 characters, not 'PIECE'."),
    ],
    ids=["not-an-object", "key-sent", "unknown-property", "null", "missing", "not-text", "blank", "too-long",
         "not-a-date", "date-out-of-range", "no-items", "results-not-a-list", "no-navigation", "too-many-items",
         "item-not-an-object", "item-key-sent", "unknown-item-property", "no-quantity", "unit-too-long"],
)  # fmt: skip
def test_a_sales_order_it_cannot_take_is_refused_whole(program: Program, state: SystemState, body: object, says: str):
    answer = program.post(ORDERS, body)

    assert refusal(answer) == (400, says)
    assert_nothing_kept(state)


@pytest.mark.parametrize(
    "quantity", ["0", "-1", "1.0001", "lots", "NaN", "Infinity", "10000000000", "1e30", True, None, [2]]
)
def test_a_quantity_that_is_not_above_0_with_at_most_3_places_is_refused(
    program: Program, state: SystemState, quantity: object
):
    answer = program.post(ORDERS, order({**order_item(), "RequestedQuantity": quantity}))

    status, says = refusal(answer)
    assert status == 400
    assert says in {
        f"RequestedQuantity must be a number above 0 with at most 3 decimal places, not {quantity!r}.",
        "RequestedQuantity is required.",
    }
    assert_nothing_kept(state)


def test_a_sales_order_naming_a_material_not_held_is_refused_whole(program: Program, state: SystemState):
    answer = program.post(ORDERS, order(order_item(quantity=1), order_item("FG-9999", 1)))

    assert refusal(answer) == (400, "The material FG-9999 does not exist or is not activated.")
    assert_nothing_kept(state)


def test_a_material_in_a_unit_but_its_base_unit_is_refused(program: Program, state: SystemState):
    answer = program.post(DOCUMENTS, goods_issue(issue_item(EntryUnit="EA")))

    assert refusal(answer) == (400, "Unit EA is not defined for material FG-1001.")
    assert_nothing_kept(state)


@pytest.mark.parametrize(
    ("body", "says"),
    [
        (goods_issue(GoodsMovementCode="08"), "GoodsMovementCode must be one of 01, 02, 03, 04, 05, 06, 07, not '08'."),
        (goods_issue(MaterialDocumentYear="2027"), "MaterialDocumentYear is given by ERP 1: leave it out of the A_MaterialDocumentHeader."),
        (goods_issue(issue_item(Plant="10100")), "Plant must be 1 to 4 characters, not '10100'."),
        (goods_issue(issue_item(MaterialDocument="1")), "MaterialDocument is given by ERP 1: leave it out of the A_MaterialDocumentItem."),
    ],
    ids=["code", "year-sent", "plant-too-long", "item-key-sent"],
)  # fmt: skip
def test_a_goods_movement_it_cannot_take_is_refused_whole(
    program: Program, state: SystemState, body: object, says: str
):
    assert refusal(program.post(DOCUMENTS, body)) == (400, says)
    assert_nothing_kept(state)


def test_a_posting_that_is_not_json_is_refused(program: Program):
    answer = program.client.post(
        ORDERS,
        content=b"{",
        headers={**program.signed_in, "X-CSRF-Token": program.token, "Content-Type": "application/json"},
    )

    assert refusal(answer) == (400, "The body is not JSON.")


@pytest.mark.parametrize("token", [False, "not-the-token"])
def test_a_posting_without_the_security_token_is_refused(program: Program, state: SystemState, token: str | bool):
    answer = program.post(ORDERS, order(), token=token)

    assert (answer.status_code, answer.headers["x-csrf-token"]) == (403, "Required")
    assert_nothing_kept(state)


def test_a_posting_while_the_security_token_has_expired_is_refused(program: Program, state: SystemState):
    state.set_scenario("csrf-token-expired", Setting(on=True))

    assert program.post(DOCUMENTS, goods_issue()).status_code == 403
    assert_nothing_kept(state)


@pytest.mark.parametrize(
    ("scenario", "status"),
    [("failed-call", 500), ("refused-call", 403), ("call-limit-reached", 429), ("sign-in-expired", 401),
     ("dropped-call", 200)],
)  # fmt: skip
def test_a_posting_a_call_fault_answers_makes_nothing(program: Program, state: SystemState, scenario: str, status: int):
    state.set_scenario(scenario, Setting(on=True))

    assert program.post(ORDERS, order()).status_code == status
    assert_nothing_kept(state)


def test_a_posting_while_the_allow_list_refuses_every_call_makes_nothing(program: Program, state: SystemState):
    state.set_scenario("allow-list-refused", Setting(on=True))

    answer = program.post(ORDERS, order())

    assert (answer.status_code, answer.text) == (403, "Forbidden: the integration flow does not allow this call.")
    assert_nothing_kept(state)


def test_a_posting_is_refused_whole_when_its_items_would_not_fit(
    program: Program, state: SystemState, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("fcon_simulator.erp.postings.MAX_ENTRIES", 2)
    program.post(ORDERS, order())

    answer = program.post(ORDERS, order(order_item(), order_item()))

    assert refusal(answer) == (400, "Sales order items are full: a simulated system holds at most 2 of a kind.")
    assert (len(state.entries("sales-orders")), len(state.received("sales-order-items"))) == (1, 1)


def test_a_posting_is_refused_while_its_kind_is_full(
    program: Program, state: SystemState, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("fcon_simulator.state.MAX_ENTRIES", 1)
    program.post(DOCUMENTS, goods_issue())

    status, says = refusal(program.post(DOCUMENTS, goods_issue()))

    assert (status, says.startswith("Material documents are full")) == (400, True)
    assert len(state.received("material-document-items")) == 1


# -- read back through the read iFlow --------------------------------------------------


def test_a_sales_order_is_read_with_its_items_when_expanded(program: Program):
    program.post(ORDERS, order(order_item(), order_item("FG-1002", 3)))
    program.post(ORDERS, order(PurchaseOrderByCustomer="INV-000002"))

    answer = program.read(SALES_ORDERS_PATH + "('1000000001')", **{"$expand": "to_Item", "$format": "json"})

    body = answer.json()["d"]
    assert answer.headers["etag"] == body["__metadata"]["etag"]
    assert [(item["SalesOrderItem"], item["Material"]) for item in body["to_Item"]["results"]] == [
        ("10", "FG-1001"),
        ("20", "FG-1002"),
    ]
    assert body["__metadata"]["uri"].startswith("http://testserver/http/fcon/read/")


def test_without_expand_a_sales_order_is_read_without_its_items(program: Program):
    program.post(ORDERS, order())

    assert "to_Item" not in program.read(SALES_ORDERS_PATH + "(SalesOrder='1000000001')").json()["d"]


def test_the_sales_orders_are_listed_each_with_its_own_items(program: Program):
    program.post(ORDERS, order(order_item("FG-1003")))
    program.post(ORDERS, order(order_item("FG-1004")))

    answer = program.read(SALES_ORDERS_PATH, **{"$expand": "to_Item", "$inlinecount": "allpages"})

    body = answer.json()["d"]
    assert body["__count"] == "2"
    assert [order["to_Item"]["results"][0]["Material"] for order in body["results"]] == ["FG-1003", "FG-1004"]


def test_a_select_keeps_the_items_only_when_it_names_them(program: Program):
    program.post(ORDERS, order())

    named = program.read(SALES_ORDERS_PATH, **{"$expand": "to_Item", "$select": "SalesOrder,to_Item"})
    unnamed = program.read(SALES_ORDERS_PATH, **{"$expand": "to_Item", "$select": "SalesOrder"})

    assert sorted(named.json()["d"]["results"][0]) == ["SalesOrder", "__metadata", "to_Item"]
    assert sorted(unnamed.json()["d"]["results"][0]) == ["SalesOrder", "__metadata"]


def test_a_material_document_is_read_by_its_year_and_number_with_its_items(program: Program):
    program.post(DOCUMENTS, goods_issue())
    key = "(MaterialDocument='4900000001',MaterialDocumentYear='2027')"  # in any order

    answer = program.read(MATERIAL_DOCUMENTS_PATH + key, **{"$expand": "to_MaterialDocumentItem"})

    body = answer.json()["d"]
    assert (body["MaterialDocument"], body["PostingDate"]) == ("4900000001", f"/Date({START_DAY_MS})/")
    assert [item["GoodsMovementType"] for item in body["to_MaterialDocumentItem"]["results"]] == ["251"]


def test_a_material_document_of_another_year_is_not_found(program: Program):
    program.post(DOCUMENTS, goods_issue())

    answer = program.read(MATERIAL_DOCUMENTS_PATH + "(MaterialDocumentYear='2026',MaterialDocument='4900000001')")

    assert refusal(answer) == (
        404,
        "Material documents hold no MaterialDocumentYear='2026',MaterialDocument='4900000001'.",
    )


def test_a_sales_order_not_held_is_not_found(program: Program):
    assert refusal(program.read(SALES_ORDERS_PATH + "('1000000001')")) == (404, "Sales orders hold no '1000000001'.")


@pytest.mark.parametrize(
    ("path", "says"),
    [
        (MATERIAL_DOCUMENTS_PATH + "('4900000001')",
         "The key must name MaterialDocumentYear and MaterialDocument, such as (MaterialDocumentYear='...',MaterialDocument='...')."),
        (MATERIAL_DOCUMENTS_PATH + "(MaterialDocumentYear='2027',MaterialDocumentYear='2027')",
         "The key must name MaterialDocumentYear and MaterialDocument, such as (MaterialDocumentYear='...',MaterialDocument='...')."),
        (MATERIAL_DOCUMENTS_PATH + "(MaterialDocumentYear='2027',)",
         "The key must name MaterialDocumentYear and MaterialDocument, such as (MaterialDocumentYear='...',MaterialDocument='...')."),
        (MATERIAL_DOCUMENTS_PATH + "(MaterialDocumentYear='2027',Plant='1010')",
         "The key must name MaterialDocumentYear and MaterialDocument, such as (MaterialDocumentYear='...',MaterialDocument='...')."),
        (SALES_ORDERS_PATH + "(Material='FG-1001')", "The key must be a quoted text, such as ('FG-1001')."),
    ],
    ids=["one-field", "a-field-twice", "a-comma-after", "another-field", "single-key-misnamed"],
)  # fmt: skip
def test_a_key_that_is_not_the_sets_is_refused(program: Program, path: str, says: str):
    assert refusal(program.read(path)) == (400, says)


@pytest.mark.parametrize(
    ("path", "expand", "says"),
    [
        (SALES_ORDERS_PATH, "to_Partner", "$expand can only name to_Item, to_Item/to_PricingElement, not 'to_Partner'."),
        (SALES_ORDERS_PATH + "('1000000001')", "to_Item/to_ScheduleLine", "$expand can only name to_Item, to_Item/to_PricingElement, not 'to_Item/to_ScheduleLine'."),
    ],
    ids=["list", "one"],
)  # fmt: skip
def test_an_expand_of_anything_but_the_items_or_their_prices_is_refused(
    program: Program, path: str, expand: str, says: str
):
    program.post(ORDERS, order())

    assert refusal(program.read(path, **{"$expand": expand})) == (400, says)


def test_the_data_faults_apply_to_the_sales_orders_read(program: Program, state: SystemState):
    program.post(ORDERS, order())
    state.set_scenario("duplicates", Setting(on=True))

    answer = program.read(SALES_ORDERS_PATH, **{"$expand": "to_Item"})

    assert [len(order["to_Item"]["results"]) for order in answer.json()["d"]["results"]] == [1, 1]


# -- kept with the state ---------------------------------------------------------------


def test_the_documents_and_their_items_are_there_after_a_restart(clock: Clock, tmp_path: Path):
    store = Store(str(tmp_path / "simulator.sqlite3"))
    before = SystemState(erp_system({}), clock=clock, store=store)
    with TestClient(before.system.app(before)) as client:
        Program(client).post(ORDERS, order())

    after = SystemState(erp_system({}), clock=clock, store=store)
    with TestClient(after.system.app(after)) as client:
        program = Program(client)
        read = program.read(SALES_ORDERS_PATH + "('1000000001')", **{"$expand": "to_Item"}).json()["d"]
        next_order = program.post(ORDERS, order()).json()["d"]["SalesOrder"]
    store.close()

    assert [item["Material"] for item in read["to_Item"]["results"]] == ["FG-1001"]
    assert next_order == "1000000002"


class StopsAtTheSecondItem(Store):
    """A state file whose writing stops at a document's second item, as when the simulator stops half way."""

    def put_received(self, system: str, kind: str, key: str, values: Mapping[str, object]) -> None:
        if values.get("SalesOrderItem") == "20":
            raise RuntimeError("stopped half way")
        super().put_received(system, kind, key, values)


def test_a_posting_stopped_half_way_leaves_nothing_of_it_in_the_state_file(clock: Clock, tmp_path: Path):
    store = StopsAtTheSecondItem(str(tmp_path / "simulator.sqlite3"))
    before = SystemState(erp_system({}), clock=clock, store=store)
    with TestClient(before.system.app(before)) as client, pytest.raises(RuntimeError):
        Program(client).post(ORDERS, order(order_item(), order_item("FG-1002")))

    after = SystemState(erp_system({}), clock=clock, store=store)
    store.close()

    assert_nothing_kept(after)


def test_a_reset_forgets_the_documents_and_their_items(program: Program, state: SystemState):
    program.post(ORDERS, order())
    program.post(DOCUMENTS, goods_issue())

    state.reset()

    assert_nothing_kept(state)
