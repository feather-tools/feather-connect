"""The tests of the ERP materials feed, with simulated ERP records and the flow library's test kit: `fcon test` runs them.

The records are shaped as the ERP's web API gives them (ERP 1, the simulated ERP); the POS and the
shop's database are a memory destination per route, keeping each key's latest record as `PUT` by
key and the Postgres package's `upsert` do.
"""

from decimal import Decimal

from erp_materials_to_pos.flows import (
    MATERIALS_TO_POS,
    MATERIALS_TO_POSTGRES,
    PRICES_TO_POS,
    PRICES_TO_POSTGRES,
    materials_feed,
    prices_feed,
)

from fcon_sdk.engine import MemoryEngine
from fcon_sdk.testing import MemoryDestination, MemorySource


def erp_material(
    material: str = "TEA-001", name: str = "Masala tea", *, changed: str = "2026-12-01T10:00:00+00:00"
) -> dict[str, object]:
    """A material as the ERP gives it."""
    return {"material": material, "name": name, "unit": "PC", "changed_at": changed}


def erp_price(
    material: str = "TEA-001", amount: str = "120.00", *, changed: str = "2026-12-01T10:00:00+00:00"
) -> dict[str, object]:
    """A material's price as the ERP gives it, the amount as a decimal text."""
    return {"material": material, "amount": amount, "currency": "INR", "changed_at": changed}


def destinations(*routes: str) -> dict[str, MemoryDestination]:
    """A memory destination for each route, by its name."""
    return {route: MemoryDestination(route) for route in routes}


def test_a_material_reaches_the_pos_as_an_item(fcon_engine: MemoryEngine) -> None:
    source = MemorySource([erp_material()], key="material", cursor="changed_at")
    result = fcon_engine.run(
        materials_feed,
        sources={"materials": source},
        destinations=destinations(MATERIALS_TO_POS, MATERIALS_TO_POSTGRES),
    )
    assert [change.record for change in result.received(MATERIALS_TO_POS)] == [
        {"material": "TEA-001", "name": "Masala tea", "unit": "PC"}
    ]


def test_a_material_reaches_the_shop_as_a_row_of_its_columns(fcon_engine: MemoryEngine) -> None:
    source = MemorySource([erp_material()], key="material", cursor="changed_at")
    result = fcon_engine.run(
        materials_feed,
        sources={"materials": source},
        destinations=destinations(MATERIALS_TO_POS, MATERIALS_TO_POSTGRES),
    )
    assert [change.record for change in result.received(MATERIALS_TO_POSTGRES)] == [
        {"material": "TEA-001", "name": "Masala tea", "unit": "PC"}
    ]


def test_a_price_reaches_the_pos_as_the_erp_gives_its_amount(fcon_engine: MemoryEngine) -> None:
    source = MemorySource([erp_price()], key="material", cursor="changed_at")
    result = fcon_engine.run(
        prices_feed, sources={"prices": source}, destinations=destinations(PRICES_TO_POS, PRICES_TO_POSTGRES)
    )
    assert [change.record for change in result.received(PRICES_TO_POS)] == [
        {"material": "TEA-001", "amount": "120.00", "currency": "INR"}
    ]


def test_a_price_reaches_the_shop_as_a_decimal_amount(fcon_engine: MemoryEngine) -> None:
    source = MemorySource([erp_price()], key="material", cursor="changed_at")
    result = fcon_engine.run(
        prices_feed, sources={"prices": source}, destinations=destinations(PRICES_TO_POS, PRICES_TO_POSTGRES)
    )
    assert [change.record for change in result.received(PRICES_TO_POSTGRES)] == [
        {"material": "TEA-001", "amount": Decimal("120.00"), "currency": "INR"}
    ]


def test_only_a_changed_price_is_sent_again(fcon_engine: MemoryEngine) -> None:
    source = MemorySource([erp_price(), erp_price("TEA-002", "110.00")], key="material", cursor="changed_at")
    routes = destinations(PRICES_TO_POS, PRICES_TO_POSTGRES)
    fcon_engine.run(prices_feed, sources={"prices": source}, destinations=routes)
    source.put(erp_price(amount="135.00", changed="2026-12-02T09:00:00+00:00"))
    again = fcon_engine.run(prices_feed, sources={"prices": source}, destinations=routes)
    assert [change.record for change in again.received(PRICES_TO_POS)] == [
        {"material": "TEA-001", "amount": "135.00", "currency": "INR"}
    ]


def test_both_flows_run_every_15_minutes_unless_an_operator_says_otherwise() -> None:
    assert (materials_feed.schedule, prices_feed.schedule) == ("every 15m", "every 15m")
