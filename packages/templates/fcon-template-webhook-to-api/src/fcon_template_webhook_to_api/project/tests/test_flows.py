"""The tests of the webhook to API flow, with simulated API records and the flow library's test kit: `fcon test` runs them.

On the hub a signed webhook names a material and the hub fetches it from the ERP; here a memory
source stands in for the ERP, giving the records as the ERP's web API gives one material (ERP 1,
the simulated ERP). The POS is a memory destination, keeping each key's latest item as `PUT` by key does.
"""

from webhook_to_api.flows import ITEMS_TO_POS, materials, materials_to_pos

import fcon_sdk as fc
from fcon_sdk.engine import MemoryEngine
from fcon_sdk.testing import MemoryDestination, MemorySource


def erp_material(name: str = "Masala tea") -> dict[str, object]:
    """The material TEA-001 as the ERP gives it."""
    return {"material": "TEA-001", "name": name, "unit": "PC", "changed_at": "2026-12-01T10:00:00+00:00"}


def test_a_material_reaches_the_pos_as_an_item(fcon_engine: MemoryEngine) -> None:
    result = fcon_engine.run(
        materials_to_pos,
        sources={"materials": MemorySource([erp_material("Masala chai")], key="material")},
        destinations={ITEMS_TO_POS: MemoryDestination(ITEMS_TO_POS)},
    )
    assert [change.record for change in result.received(ITEMS_TO_POS)] == [
        {"material": "TEA-001", "name": "Masala chai", "unit": "PC"}
    ]


def test_the_materials_are_told_of_by_a_webhook_signed_with_its_secret() -> None:
    assert materials.change == fc.Events(secret=fc.Secret("erp_webhook"), signature="hmac-sha256")


def test_the_flow_runs_when_a_webhook_names_a_material_not_on_a_schedule() -> None:
    assert materials_to_pos.schedule is None
