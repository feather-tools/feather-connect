"""The ERP materials feed: an ERP's materials and their prices, sent to the POS and written into the shop's database.

Two flows, each on its own schedule, every 15 minutes unless an operator sets another:

- `materials-feed` reads the dataset `materials` from the ERP, by what changed since the last read,
  and sends each material to two routes: `materials-to-pos`, which sets it as an item of the POS
  (`PUT /api/items/{material}`), and `materials-to-postgres`, which writes it into the table
  `materials` by its number.
- `prices-feed` reads the dataset `prices` the same way and sends each price to `prices-to-pos`
  (`PUT /api/prices/{material}`) and to `prices-to-postgres`, the table `prices`.

Each is read once and kept by the hub; each route takes what it needs (`item`, `pos_price`,
`price_row`). The connections are "erp" (read; OAuth2 with client details), "pos" (write; OAuth2
with a refresh token) and "shop-db" (the shop's Postgres): their values are in fcon.toml and
fcon.local.toml for a local run, and set by the operator on a server. A read by change time sees
no deletes, so a material deleted in the ERP stays at the POS and in the database.
"""

from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import fcon_connector_http as http
import fcon_sdk as fc
from fcon_connector_postgres import package as postgres

ERP_CONNECTION, POS_CONNECTION, SHOP_CONNECTION = "erp", "pos", "shop-db"
SCHEDULE = "every 15m"  # the code's default: an operator changes it, and clears it back, in the catalog
LOOK_BACK = timedelta(minutes=10)  # each read starts again this long before the last change it saw
PAGE_SIZE = 200  # the most records the ERP gives in a page
MATERIALS_TO_POS, MATERIALS_TO_POSTGRES = "materials-to-pos", "materials-to-postgres"
PRICES_TO_POS, PRICES_TO_POSTGRES = "prices-to-pos", "prices-to-postgres"


def erp_list(kind: str) -> fc.Source:
    """The ERP's list of `kind` (materials or prices), read a page at a time by what changed since the last read."""
    return http.package.stream(
        "records",
        connection=ERP_CONNECTION,
        path=f"/api/{kind}",
        records=kind,
        key="material",
        pages=http.PageNumber("page", size=PAGE_SIZE, size_param="per_page"),
        changed=http.ChangedSince("changed_since", field="changed_at"),
        overlap=LOOK_BACK,
    )


def pos_write(path: str) -> fc.Destination:
    """A write to the POS that sets the whole record by its material number, at `path`."""
    return http.package.operation(
        "records", connection=POS_CONNECTION, key="material", set=http.Call("PUT", path), repeat=http.SetById()
    )


def shop_table(table: str) -> fc.Destination:
    """A write into the shop's table `table`, by the material number."""
    return postgres.operation("upsert", connection=SHOP_CONNECTION, table=table, key="material")


materials = fc.Dataset("materials", source=erp_list("materials"))
prices = fc.Dataset("prices", source=erp_list("prices"))

materials_to_pos = fc.Route(pos_write("/api/items/{key}"), name=MATERIALS_TO_POS)
materials_to_postgres = fc.Route(shop_table("materials"), name=MATERIALS_TO_POSTGRES)
prices_to_pos = fc.Route(pos_write("/api/prices/{key}"), name=PRICES_TO_POS)
prices_to_postgres = fc.Route(shop_table("prices"), name=PRICES_TO_POSTGRES)

materials_feed = fc.Flow("materials-feed", materials, to=[materials_to_pos, materials_to_postgres], schedule=SCHEDULE)
prices_feed = fc.Flow("prices-feed", prices, to=[prices_to_pos, prices_to_postgres], schedule=SCHEDULE)


def item(material: Mapping[str, object]) -> dict[str, object]:
    """The ERP's material as the POS takes an item, and as a row of the table `materials`: its number, name and unit."""
    return {"material": material.get("material"), "name": material.get("name"), "unit": material.get("unit")}


def pos_price(price: Mapping[str, object]) -> dict[str, object]:
    """The ERP's price as the POS takes it: the amount as the ERP gives it, a decimal text such as "120.00"."""
    return {"material": price.get("material"), "amount": price.get("amount"), "currency": price.get("currency")}


def price_row(price: Mapping[str, object]) -> dict[str, object]:
    """The ERP's price as a row of the table `prices`, its amount a decimal, so the database keeps it exactly."""
    return pos_price(price) | {"amount": Decimal(str(price.get("amount")))}


def _with_record(change: fc.Change, shape: Callable[[Mapping[str, object]], dict[str, object]]) -> fc.Change:
    """The change with its record reshaped by `shape`; a delete as it is."""
    if change.record is None:
        return change
    return replace(change, record=shape(change.record))


@materials_to_pos.transform
def _send_item(change: fc.Change, ctx: fc.Context) -> fc.Change:
    """The material as the POS's item."""
    return _with_record(change, item)


@materials_to_postgres.transform
def _send_material_row(change: fc.Change, ctx: fc.Context) -> fc.Change:
    """The material as the shop's row."""
    return _with_record(change, item)


@prices_to_pos.transform
def _send_pos_price(change: fc.Change, ctx: fc.Context) -> fc.Change:
    """The price as the POS takes it."""
    return _with_record(change, pos_price)


@prices_to_postgres.transform
def _send_price_row(change: fc.Change, ctx: fc.Context) -> fc.Change:
    """The price as the shop's row."""
    return _with_record(change, price_row)
