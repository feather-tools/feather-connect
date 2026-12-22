"""Each iFlow's description of itself, `GET /http/fcon/<iflow>/_info`: its version and its allow-list (issue 124).

The integration layer answers it, not the ERP (design decision 10): the read iFlow's list is the
connector's four read calls, the write iFlow's its changes and its posts, each `<METHOD> <path>`
under the iFlow. While the failure scenario `old-iflow` is on, the version is OLD_VERSION, so a
connector's self-check can be seen naming an iFlow older than its package. iflows.py answers it.
"""

from fcon_simulator.erp.metadata import metadata_path
from fcon_simulator.erp.odata import ENTITY_SETS, PRICE_SET, PRODUCT_SET
from fcon_simulator.kit import Scenario

INFO = "_info"  # its path under each iFlow
VERSION = "1.0.0"  # the iFlow's version, as the connector's package needs it
OLD_VERSION = "0.9.0"  # the version the old iFlow says
OLD_IFLOW = Scenario("old-iflow", "Old iFlow", description="_info says version 0.9.0")  # applied by iflows.py
READ_CALLS = (  # the read iFlow's allow-list: exactly the calls the connector reads with
    f"GET {PRODUCT_SET.path}",
    f"GET {metadata_path(PRODUCT_SET.service)}",
    f"GET {PRICE_SET.path}",
    f"GET {metadata_path(PRICE_SET.service)}",
)
WRITE_CALLS = tuple(  # the write iFlow's: a change of a product or a price, a document posted
    f"{'POST' if entity_set.items is not None else 'PATCH'} {entity_set.path}" for entity_set in ENTITY_SETS.values()
)
ALLOW_LISTS = {"read": READ_CALLS, "write": WRITE_CALLS}


def iflow_info(iflow: str, *, old: bool) -> dict[str, object]:
    """What `iflow` (read or write) says of itself; with `old`, the old iFlow's version."""
    return {"version": OLD_VERSION if old else VERSION, "entry_point": iflow, "allow_list": list(ALLOW_LISTS[iflow])}
