"""API to warehouse: the records of a JSON web API's list, copied into a warehouse, a DuckDB file or MotherDuck.

One flow, `materials-to-warehouse`, every 15 minutes unless an operator sets another, reads the
dataset `materials`, the ERP's list `/api/materials`, a page of 200 at a time, asking only for what
changed since the last change it saw, less 10 minutes, so a change the API commits late is still
read. It writes each material into the warehouse's table `materials` by its number, through the
route `materials-to-duckdb`, which turns the API's change time, a text, into a time (`warehouse_row`).

The connections are "erp" (read; OAuth2 with client details) and "warehouse" (write; a DuckDB file,
or MotherDuck): their values are in fcon.toml and fcon.local.toml for a local run, and set by the
operator on a server. A read by change time sees no deletes, so a material deleted in the API stays
in the warehouse. To read another API, change the path, the key, how pages follow and how what
changed is asked for below, and the warehouse's table in sql/warehouse.sql.
"""

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timedelta

import fcon_connector_http as http
import fcon_sdk as fc
from fcon_connector_duckdb import package as duckdb

ERP_CONNECTION, WAREHOUSE_CONNECTION = "erp", "warehouse"
SCHEDULE = "every 15m"  # the code's default: an operator changes it, and clears it back, in the catalog
LOOK_BACK = timedelta(minutes=10)  # each read starts again this long before the last change it saw
PAGE_SIZE = 200  # the most records the API gives in a page
MATERIALS_TO_DUCKDB = "materials-to-duckdb"

materials = fc.Dataset(
    "materials",
    source=http.package.stream(
        "records",
        connection=ERP_CONNECTION,
        path="/api/materials",
        records="materials",
        key="material",
        pages=http.PageNumber("page", size=PAGE_SIZE, size_param="per_page"),
        changed=http.ChangedSince("changed_since", field="changed_at"),
        overlap=LOOK_BACK,
    ),
)

materials_to_duckdb = fc.Route(
    duckdb.operation("upsert", connection=WAREHOUSE_CONNECTION, table="materials", key="material"),
    name=MATERIALS_TO_DUCKDB,
)

materials_to_warehouse = fc.Flow("materials-to-warehouse", materials, to=[materials_to_duckdb], schedule=SCHEDULE)


def warehouse_row(material: Mapping[str, object]) -> dict[str, object]:
    """The API's material as a row of the warehouse's table `materials`: its number, name and unit, its change time a time."""
    return {
        "material": material.get("material"),
        "name": material.get("name"),
        "unit": material.get("unit"),
        "changed_at": datetime.fromisoformat(str(material.get("changed_at"))),
    }


@materials_to_duckdb.transform
def _send_row(change: fc.Change, ctx: fc.Context) -> fc.Change:
    """The material as the warehouse's row; a delete as it is."""
    if change.record is None:
        return change
    return replace(change, record=warehouse_row(change.record))
