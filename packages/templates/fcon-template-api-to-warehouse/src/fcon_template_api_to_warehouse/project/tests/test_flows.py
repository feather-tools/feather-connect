"""The tests of the API to warehouse flow, with simulated API records and the flow library's test kit: `fcon test` runs them.

The records are shaped as the ERP's web API gives its materials (ERP 1, the simulated ERP); the
warehouse is a memory destination, keeping each key's latest row as the DuckDB package's `upsert` does.
"""

from datetime import UTC, datetime

from api_to_warehouse.flows import MATERIALS_TO_DUCKDB, materials_to_warehouse

from fcon_sdk.engine import MemoryEngine
from fcon_sdk.testing import MemoryDestination, MemorySource


def erp_material(name: str = "Masala tea", *, changed: str = "2026-12-01T10:00:00+00:00") -> dict[str, object]:
    """The material TEA-001 as the ERP gives it, its change time a text."""
    return {"material": "TEA-001", "name": name, "unit": "PC", "changed_at": changed}


def run_once(engine: MemoryEngine, source: MemorySource) -> list[object]:
    """The rows one run of the flow sends the warehouse."""
    warehouse = {MATERIALS_TO_DUCKDB: MemoryDestination(MATERIALS_TO_DUCKDB)}
    result = engine.run(materials_to_warehouse, sources={"materials": source}, destinations=warehouse)
    return [change.record for change in result.received(MATERIALS_TO_DUCKDB)]


def test_a_material_reaches_the_warehouse_with_its_change_time_a_time(fcon_engine: MemoryEngine) -> None:
    source = MemorySource([erp_material()], key="material", cursor="changed_at")
    assert run_once(fcon_engine, source) == [
        {"material": "TEA-001", "name": "Masala tea", "unit": "PC", "changed_at": datetime(2026, 12, 1, 10, tzinfo=UTC)}
    ]


def test_only_a_changed_material_is_sent_again(fcon_engine: MemoryEngine) -> None:
    source = MemorySource([erp_material()], key="material", cursor="changed_at")
    run_once(fcon_engine, source)
    source.put(erp_material("Masala chai", changed="2026-12-02T09:00:00+00:00"))
    assert run_once(fcon_engine, source) == [
        {"material": "TEA-001", "name": "Masala chai", "unit": "PC", "changed_at": datetime(2026, 12, 2, 9, tzinfo=UTC)}
    ]


def test_the_flow_runs_every_15_minutes_unless_an_operator_says_otherwise() -> None:
    assert materials_to_warehouse.schedule == "every 15m"
