"""Feather Connect's connector for SAP S/4HANA through SAP Integration Suite (CPI) (issue #124; ADR 0047).

`package` is the one `ConnectorPackage` the `fcon.connectors` entry point names, shown as
"Connector for SAP S/4HANA through SAP Integration Suite (CPI)". Its connection is
`SapS4CpiSettings`, signed in by the hub with a CPI technical user's client credentials (ADR
0044); the write side signs in with the read side's client id and client secret unless the
operator gives it its own (#218). Every call goes through the customer's one iFlow, `fcon`: a read to its read entry point,
checked first against the package's allow-list (design decisions 1 and 4). The streams
"products" is read by SAP's change time, less ten minutes; "prices" by SAP's day count on the
condition record (design decision 3b). Both are listed in full and fetched by key; "prices" may
be read one sales area at a time (design decision 9). Testing the
connection checks the iFlow's version and allow-list, then each API's metadata (design decision 8). The
operations "sales_orders" and "goods_movements" post each sale into SAP through the write entry
point, searching first for a sale that may have been sent (sap-s4-cpi-writes, #154). Depends only
on the connector kit: never on the server, the command line, another connector or a flow (R13.16).
"""

from fcon_connector_sap_s4_cpi.checks import check_side
from fcon_connector_sap_s4_cpi.paging import CHANGE_TIME, OVERLAP
from fcon_connector_sap_s4_cpi.posting import MATERIAL_DOCUMENT, SALES_ORDER, GoodsMovements, SalesOrders
from fcon_connector_sap_s4_cpi.prices import DAYS_SINCE_CHANGE, PriceSource
from fcon_connector_sap_s4_cpi.products import ProductSource
from fcon_connector_sap_s4_cpi.settings import SapS4CpiSettings
from fcon_sdk.change_detection import Cursor
from fcon_sdk.kit import Capabilities, ConnectorPackage, OAuth2, Operation, Stream

CHANGED = Cursor(CHANGE_TIME, OVERLAP)  # SAP's change time, read again over ten minutes
# A price has no change time: its source reads by SAP's day count from where the last read began
# (design decision 3b). The kit shows a cursor's field only in the catalog, so it names that count.
DAYS_COUNTED = Cursor(DAYS_SINCE_CHANGE, OVERLAP)

package = ConnectorPackage(
    name="fcon-connector-sap-s4-cpi",
    system="SAP S/4HANA through SAP Integration Suite (CPI)",
    connection=SapS4CpiSettings,
    capabilities=Capabilities(read_modes=("cursor", "full", "events"), repeat_safe="search_first"),
    streams=(
        Stream("products", ProductSource, key="Product", change=CHANGED),
        Stream("prices", PriceSource, key="PriceKey", change=DAYS_COUNTED, overridable=("sales_area",)),
    ),
    # Keyed by the reference the connector sets to the sale's id; the write side's check covers both (design 8).
    operations=(
        Operation("sales_orders", SalesOrders, key=SALES_ORDER.reference),
        Operation("goods_movements", GoodsMovements, key=MATERIAL_DOCUMENT.reference),
    ),
    check=check_side,
    sign_in=OAuth2(
        grant="client_credentials",
        token_url="token_url",  # noqa: S106  # the names of the connection's fields, not their values
        client_id="client_id",
        client_secret="client_secret",  # noqa: S106  # likewise
        base_url="base_url",
        # One CPI client may serve both sides: CPI's roles and each side's allow-list keep them apart (#218).
        write_uses_read_client=True,
    ),
)

__all__ = ["SapS4CpiSettings", "package"]
