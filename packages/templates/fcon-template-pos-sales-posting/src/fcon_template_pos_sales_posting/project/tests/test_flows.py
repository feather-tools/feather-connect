"""The tests of the POS sales posting, with simulated POS bills and the flow library's test kit: `fcon test` runs them.

The bills are shaped as the POS's web API gives them (POS 1, the simulated POS), each with its
lines; the ERP, the shop's database and the sales report are a memory destination per route,
keeping each key's latest record as `PUT` by key and the database packages' `upsert` do.
"""

from datetime import UTC, datetime
from decimal import Decimal

from pos_sales_posting.flows import BILLS_TO_DUCKDB, BILLS_TO_POSTGRES, SALES_TO_ERP, sales_posting

from fcon_sdk.engine import MemoryEngine
from fcon_sdk.testing import MemoryDestination, MemorySource

ROUTES = (SALES_TO_ERP, BILLS_TO_POSTGRES, BILLS_TO_DUCKDB)


def pos_line(line: int, material: str, name: str, quantity: int, price: str, amount: str) -> dict[str, object]:
    """One line of a bill as the POS gives it."""
    return {"line": line, "material": material, "name": name, "quantity": quantity, "price": price, "amount": amount}


def pos_bill(bill: str = "B-0006", *lines: dict[str, object], total: str = "405.00") -> dict[str, object]:
    """A bill as the POS gives it, with its lines: 3 Masala tea at 135.00 unless `lines` say otherwise."""
    return {
        "bill": bill,
        "sold_at": "2027-01-07T10:15:00Z",
        "currency": "INR",
        "total": total,
        "changed_at": "2027-01-07T10:15:00Z",
        "lines": list(lines) or [pos_line(1, "TEA-001", "Masala tea", 3, "135.00", "405.00")],
    }


def large_bill() -> dict[str, object]:
    """The bill B-0007: 30 espresso machines at 349.00, 10470.00 in all, more than a sale may be without approval."""
    return pos_bill("B-0007", pos_line(1, "FG-1001", "Espresso machine", 30, "349.00", "10470.00"), total="10470.00")


def bills_source(*bills: dict[str, object]) -> MemorySource:
    """Simulated POS bills, read by what changed."""
    return MemorySource(bills, key="bill", cursor="changed_at")


def destinations() -> dict[str, MemoryDestination]:
    """A memory destination for each of the flow's routes, by its name."""
    return {route: MemoryDestination(route) for route in ROUTES}


def test_a_bill_reaches_the_erp_as_a_sale(fcon_engine: MemoryEngine) -> None:
    result = fcon_engine.run(sales_posting, sources={"bills": bills_source(pos_bill())}, destinations=destinations())
    assert [change.record for change in result.received(SALES_TO_ERP)] == [
        {
            "bill": "B-0006",
            "sold_at": "2027-01-07T10:15:00Z",
            "currency": "INR",
            "total": "405.00",
            "lines": [{"line": 1, "material": "TEA-001", "quantity": 3, "price": "135.00", "amount": "405.00"}],
        }
    ]


def test_a_bill_reaches_the_shop_as_one_row_with_its_lines(fcon_engine: MemoryEngine) -> None:
    result = fcon_engine.run(sales_posting, sources={"bills": bills_source(pos_bill())}, destinations=destinations())
    assert [change.record for change in result.received(BILLS_TO_POSTGRES)] == [
        {
            "bill": "B-0006",
            "sold_at": datetime(2027, 1, 7, 10, 15, tzinfo=UTC),
            "currency": "INR",
            "total": Decimal("405.00"),
            "lines": [pos_line(1, "TEA-001", "Masala tea", 3, "135.00", "405.00")],
        }
    ]


def test_the_sales_report_gets_the_same_row_as_the_shop(fcon_engine: MemoryEngine) -> None:
    result = fcon_engine.run(sales_posting, sources={"bills": bills_source(pos_bill())}, destinations=destinations())
    assert [change.record for change in result.received(BILLS_TO_DUCKDB)] == [
        change.record for change in result.received(BILLS_TO_POSTGRES)
    ]


def test_a_sale_of_more_than_10000_waits_for_approval(fcon_engine: MemoryEngine) -> None:
    result = fcon_engine.run(sales_posting, sources={"bills": bills_source(large_bill())}, destinations=destinations())
    assert (result.received(SALES_TO_ERP), [hold.key for hold in result.holds(SALES_TO_ERP)]) == ([], ["B-0007"])


def test_a_sale_waiting_for_approval_is_already_in_the_shop(fcon_engine: MemoryEngine) -> None:
    result = fcon_engine.run(sales_posting, sources={"bills": bills_source(large_bill())}, destinations=destinations())
    assert [change.key for change in result.received(BILLS_TO_POSTGRES)] == ["B-0007"]


def test_an_approved_sale_reaches_the_erp(fcon_engine: MemoryEngine) -> None:
    source, routes = bills_source(large_bill()), destinations()
    fcon_engine.run(sales_posting, sources={"bills": source}, destinations=routes)
    fcon_engine.approve(sales_posting, SALES_TO_ERP)
    again = fcon_engine.run(sales_posting, sources={"bills": source}, destinations=routes)
    assert [(change.key, (change.record or {})["total"]) for change in again.received(SALES_TO_ERP)] == [
        ("B-0007", "10470.00")
    ]


def test_a_sale_of_exactly_10000_is_posted_at_once(fcon_engine: MemoryEngine) -> None:
    bill = pos_bill("B-0008", pos_line(1, "FG-1001", "Espresso machine", 1, "10000.00", "10000.00"), total="10000.00")
    result = fcon_engine.run(sales_posting, sources={"bills": bills_source(bill)}, destinations=destinations())
    assert [change.key for change in result.received(SALES_TO_ERP)] == ["B-0008"]


def test_the_flow_runs_every_5_minutes_unless_an_operator_says_otherwise() -> None:
    assert sales_posting.schedule == "every 5m"
