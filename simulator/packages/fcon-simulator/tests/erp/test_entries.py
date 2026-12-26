"""Tests of ERP 1's declaration, starting set and automatic mode (design decisions 1 and 3; task 3.8)."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from shop_system import START, Clock

from fcon_simulator.automatic import make_round
from fcon_simulator.erp import erp_system
from fcon_simulator.kit import Entry, Refusal, SimulatedSystem, SystemState
from fcon_simulator.plugins import installed_systems
from fcon_simulator.state import Kept, Mix
from fcon_simulator.store import Store


def test_the_erp_system_is_installed_under_its_name():
    erp = installed_systems()["erp-1"]

    assert (erp.title, erp.call_headers, erp.sends_events) == ("ERP 1", ("X-Fcon-Source",), True)


def test_the_starting_set_holds_five_products(state: SystemState):
    products = state.entries("products")

    assert [product["Product"] for product in products] == ["FG-1001", "FG-1002", "FG-1003", "FG-1004", "FG-1005"]
    assert products[0] == {
        "Product": "FG-1001",
        "ProductType": "FERT",
        "BaseUnit": "PC",
        "ProductGroup": "COFFEE",
        "GlobalTradeItemNumber": "8900000010011",
        "SalesAreas": "1000/10, 2000/10:02",
        "TaxClassification": "1",
        "ProductDescription": "Espresso machine",
    }


def test_every_product_has_a_valid_barcode(state: SystemState):
    barcodes = [str(product["GlobalTradeItemNumber"]) for product in state.entries("products")]

    assert all(is_valid_ean13(barcode) for barcode in barcodes)
    assert len(set(barcodes)) == 5


def test_the_espresso_machine_has_prices_in_two_sales_areas_and_two_condition_types(state: SystemState):
    espresso = [price for price in state.entries("prices") if price["Material"] == "FG-1001"]

    assert espresso == [
        espresso_price("0000001001", "1000", "PPR0", "349.00", ("2026-01-01", "2029-12-31")),
        espresso_price("0000001006", "1000", "PPR0", "369.00", ("2030-01-01", "9999-12-31")),
        espresso_price("0000001007", "2000", "PPR0", "339.00", ("2026-01-01", "9999-12-31")),
        espresso_price("0000001008", "1000", "ZPR1", "329.00", ("2026-01-01", "9999-12-31")),
    ]


def espresso_price(record: str, sales_organization: str, condition_type: str, amount: str, valid: tuple[str, str]):
    return {
        "ConditionRecord": record,
        "Material": "FG-1001",
        "SalesOrganization": sales_organization,
        "DistributionChannel": "10",
        "Customer": "",
        "ConditionType": condition_type,
        "ConditionRateValue": amount,
        "ConditionCurrency": "INR",
        "ConditionValidityStartDate": valid[0],
        "ConditionValidityEndDate": valid[1],
    }


def is_valid_ean13(barcode: str) -> bool:
    """Whether `barcode` is thirteen digits whose last is the check digit of the twelve before it."""
    if len(barcode) != 13 or not barcode.isdigit():
        return False
    weighted = sum(int(digit) * (3 if place % 2 else 1) for place, digit in enumerate(barcode[:12]))
    return (10 - weighted % 10) % 10 == int(barcode[12])


def test_every_product_has_a_price_in_rupees(state: SystemState):
    prices = state.entries("prices")

    assert {price["Material"] for price in prices} == set(state.keys("products"))
    assert {price["ConditionCurrency"] for price in prices} == {"INR"}


def test_automatic_mode_adds_products_numbered_after_those_held(state: SystemState):
    state.set_mode("manual", Mix(adds=2, changes=0, deletes=0))

    make_round(state)

    assert state.keys("products")[-2:] == ["FG-1006", "FG-1007"]
    assert {state.entry("products", key)["ProductType"] for key in ("FG-1006", "FG-1007")} == {"FERT"}


def test_automatic_mode_sells_a_new_product_in_one_sales_area_with_a_valid_barcode(state: SystemState):
    state.set_mode("manual", Mix(adds=1, changes=0, deletes=0))

    make_round(state)

    made = state.entry("products", "FG-1006")
    assert (made["GlobalTradeItemNumber"], made["SalesAreas"], made["TaxClassification"]) == (
        "8900000010066",
        "1000/10",
        "1",
    )


def test_automatic_mode_prices_in_the_first_sales_area(state: SystemState):
    state.set_mode("manual", Mix(adds=2, changes=0, deletes=0))

    make_round(state)

    made = [price for price in state.entries("prices") if str(price["ConditionRecord"]) > "0000001008"]
    assert {(price["SalesOrganization"], price["DistributionChannel"]) for price in made} == {("1000", "10")}


def test_automatic_mode_adds_prices_for_products_held_from_today_up_to_30_days_ahead(state: SystemState, clock: Clock):
    state.set_mode("manual", Mix(adds=2, changes=0, deletes=0))

    for _round in range(20):
        make_round(state)

    made = [price for price in state.entries("prices") if str(price["ConditionRecord"]) > "0000001008"]
    assert [price["ConditionRecord"] for price in made][:2] == ["0000001009", "0000001010"]
    assert len(made) == 40 and {price["Material"] for price in made} <= set(state.keys("products"))
    starts = {str(price["ConditionValidityStartDate"]) for price in made}
    assert min(starts) >= START.date().isoformat() and max(starts) <= "2027-03-02"
    assert {price["ConditionValidityEndDate"] for price in made} == {"9999-12-31"}


def test_the_made_prices_repeat_after_a_reset_with_the_same_seed(state: SystemState):
    state.set_mode("manual", Mix(adds=2, changes=0, deletes=0))
    make_round(state)
    first = state.entries("prices")

    state.reset()
    state.set_mode("manual", Mix(adds=2, changes=0, deletes=0))
    make_round(state)

    assert state.entries("prices") == first


def test_a_price_is_not_made_while_no_product_is_held(erp: SimulatedSystem, clock: Clock):
    state = SystemState(erp, clock=clock)
    for key in state.keys("products"):
        state.delete("products", key)
    prices = next(kind for kind in erp.serves if kind.name == "prices")

    with pytest.raises(Refusal, match="no product"):
        prices.make(state.rng, 1, making=state.making())


def test_the_posted_documents_are_served_kinds_and_their_items_kinds_received(erp: SimulatedSystem):
    assert [kind.label for kind in erp.serves] == ["Products", "Prices", "Sales orders", "Material documents"]
    assert [kind.label for kind in erp.receives] == [
        "Sales order items",
        "Sales order item prices",
        "Material document items",
    ]


def test_the_starting_set_holds_no_document(state: SystemState):
    assert state.entries("sales-orders") == state.entries("material-documents") == []


def test_automatic_mode_makes_documents_without_items_in_their_own_number_ranges(state: SystemState):
    state.add("sales-orders", {**MADE_ORDER, "SalesOrder": "1000000007"})  # a posted one: its range is apart
    state.set_mode("manual", Mix(adds=2, changes=0, deletes=0))

    make_round(state)

    orders = [order for order in state.entries("sales-orders") if order["SalesOrder"] != "1000000007"]
    assert [order["SalesOrder"] for order in orders] == ["1100000001", "1100000002"]
    assert orders[0]["SoldToParty"] in {"10100001", "10100002", "10100003", "10100004", "10100005"}
    assert (orders[0]["SalesOrderDate"], orders[1]["PurchaseOrderByCustomer"]) == ("2027-01-31", "MADE-000006")
    assert state.entries("material-documents") == [
        {"MaterialDocument": number, "MaterialDocumentYear": "2027", "GoodsMovementCode": "03",
         "PostingDate": "2027-01-31", "ReferenceDocument": ""}
        for number in ("4910000001", "4910000002")
    ]  # fmt: skip
    assert state.received("sales-order-items") == state.received("material-document-items") == []


MADE_ORDER = {
    "SalesOrderType": "OR",
    "SalesOrganization": "1010",
    "DistributionChannel": "10",
    "OrganizationDivision": "00",
    "SoldToParty": "10100001",
    "PurchaseOrderByCustomer": "INV-000001",
    "SalesOrderDate": "2027-01-31",
}


# -- a state file saved before issue 124 -------------------------------------------


@pytest.fixture
def reopened_from_before_issue_124(clock: Clock, tmp_path: Path) -> Iterator[SystemState]:
    """ERP 1 reopened from a state file saved before products had barcodes and prices sales areas."""
    store = Store(str(tmp_path / "simulator.sqlite3"))
    store.put_system("erp-1", "manual", Mix(), 0, 2)
    product: Entry = {"Product": "FG-1001", "ProductType": "FERT", "BaseUnit": "PC", "ProductGroup": "COFFEE",
                      "ProductDescription": "Espresso machine"}  # fmt: skip
    store.put_entry("erp-1", "products", "FG-1001", Kept(product, START, 1))
    price: Entry = {"ConditionRecord": "0000001001", "Material": "FG-1001", "ConditionType": "PPR0",
                    "ConditionRateValue": "349.00", "ConditionCurrency": "INR",
                    "ConditionValidityStartDate": "2026-01-01", "ConditionValidityEndDate": "9999-12-31"}  # fmt: skip
    store.put_entry("erp-1", "prices", "0000001001", Kept(price, START, 2))
    yield SystemState(erp_system({}), clock=clock, store=store)
    store.close()


def test_a_product_saved_before_barcodes_gets_one_from_its_number_in_the_first_sales_area(
    reopened_from_before_issue_124: SystemState,
):
    product = reopened_from_before_issue_124.entry("products", "FG-1001")

    assert (product["GlobalTradeItemNumber"], product["SalesAreas"], product["TaxClassification"]) == (
        "8900000010011",
        "1000/10",
        "1",
    )


def test_a_price_saved_before_sales_areas_is_in_the_first_sales_area(reopened_from_before_issue_124: SystemState):
    price = reopened_from_before_issue_124.entry("prices", "0000001001")

    assert (price["SalesOrganization"], price["DistributionChannel"], price["Customer"]) == ("1000", "10", "")
