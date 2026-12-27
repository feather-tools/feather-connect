"""Each iFlow's allow-list, the one definition of what it lets through, and its description of itself (issue 124).

`ALLOW_LISTS` names each iFlow's calls, `<METHOD> <path>` under the iFlow: the read iFlow GETs of
the products, the prices and their condition records, the documents posted and the products' and prices' `$metadata`; the
write iFlow the same GETs, a change (PATCH) of one product or price by its key, and a document
posted (POST). iflows.py lets through exactly these, a GET of an entity set's list or of one of its
entities by key; `GET /http/fcon/<iflow>/_info`, which the integration layer answers (design
decision 10), says them. While the failure scenario `old-iflow` is on, the version is OLD_VERSION,
so a connector's self-check can be seen naming an iFlow older than its package.
"""

from fcon_simulator.erp.metadata import metadata_path
from fcon_simulator.erp.odata import (
    CONDITION_RECORD_SET,
    MATERIAL_DOCUMENT_SET,
    PRICE_SET,
    PRODUCT_SET,
    SALES_ORDER_SET,
)
from fcon_simulator.kit import Scenario

INFO = "_info"  # its path under each iFlow
VERSION = "1.1.0"  # the iFlow's version, as the connector's package needs it (sap-s4-cpi-writes, design 7)
OLD_VERSION = "0.9.0"  # the version the old iFlow says
OLD_IFLOW = Scenario("old-iflow", "Old iFlow", description="_info says version 0.9.0")  # applied by iflows.py
READ_CALLS = (  # the connector's reads first, then the documents a program posted
    f"GET {PRODUCT_SET.path}",
    f"GET {metadata_path(PRODUCT_SET.service)}",
    f"GET {PRICE_SET.path}",
    f"GET {CONDITION_RECORD_SET.path}",
    f"GET {metadata_path(PRICE_SET.service)}",
    f"GET {SALES_ORDER_SET.path}",
    f"GET {MATERIAL_DOCUMENT_SET.path}",
)
WRITE_CALLS = (  # the same reads, a change of a product or a price, a document posted
    *READ_CALLS,
    f"PATCH {PRODUCT_SET.path}",
    f"PATCH {PRICE_SET.path}",
    f"POST {SALES_ORDER_SET.path}",
    f"POST {MATERIAL_DOCUMENT_SET.path}",
)
ALLOW_LISTS = {"read": READ_CALLS, "write": WRITE_CALLS}


def iflow_info(iflow: str, *, old: bool) -> dict[str, object]:
    """What `iflow` (read or write) says of itself; with `old`, the old iFlow's version."""
    return {"version": OLD_VERSION if old else VERSION, "entry_point": iflow, "allow_list": list(ALLOW_LISTS[iflow])}
