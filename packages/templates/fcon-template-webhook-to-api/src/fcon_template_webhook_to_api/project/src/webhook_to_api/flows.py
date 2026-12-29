"""Webhook to API: a record a system's signed webhook names, fetched from its JSON web API and written to a second API.

The ERP tells the hub that a material changed by a webhook: a call to the hub's address for the
dataset `materials`, `POST /hooks/<package>.materials`, whose body names the material, such as
`{"id": "evt-1", "key": "TEA-001"}`, signed with the secret `erp_webhook` the two share (an
HMAC-SHA256 of the body in the header `X-Fcon-Signature`). The hub takes no unsigned call. For each
material named, the hub fetches it from the ERP at `/api/materials/{material}` (`one=`), keeps it,
and the flow `materials-to-pos` sets it as an item of the POS (`PUT /api/items/{material}`) through
the route `items-to-pos`, which keeps the item's fields (`item`). The flow has no schedule: each
webhook starts it.

The connections are "erp" (read; OAuth2 with client details, and the webhook's secret) and "pos"
(write; OAuth2 with a refresh token): their values are in fcon.toml and fcon.local.toml for a local
run, and set by the operator on a server. A local run (`fcon run`) has no webhook: it reads the
ERP's whole list once, `/api/materials`, a page of 200 at a time, as if every material had been named.
"""

from collections.abc import Mapping
from dataclasses import replace

import fcon_connector_http as http
import fcon_sdk as fc

ERP_CONNECTION, POS_CONNECTION = "erp", "pos"
WEBHOOK_SECRET = fc.Secret("erp_webhook")  # the secret the ERP signs each webhook with; the operator sets it
PAGE_SIZE = 200  # the most records the ERP gives in a page, for a local run's read of its whole list
ITEMS_TO_POS = "items-to-pos"

materials = fc.Dataset(
    "materials",
    source=http.package.stream(
        "records",
        connection=ERP_CONNECTION,
        path="/api/materials",
        records="materials",
        key="material",
        pages=http.PageNumber("page", size=PAGE_SIZE, size_param="per_page"),
        one="/api/materials/{key}",
    ),
    change=fc.Events(secret=WEBHOOK_SECRET, signature="hmac-sha256"),
)

items_to_pos = fc.Route(
    http.package.operation(
        "records",
        connection=POS_CONNECTION,
        key="material",
        set=http.Call("PUT", "/api/items/{key}"),
        repeat=http.SetById(),
    ),
    name=ITEMS_TO_POS,
)

materials_to_pos = fc.Flow("materials-to-pos", materials, to=[items_to_pos])


def item(material: Mapping[str, object]) -> dict[str, object]:
    """The ERP's material as the POS takes an item: its number, name and unit."""
    return {"material": material.get("material"), "name": material.get("name"), "unit": material.get("unit")}


@items_to_pos.transform
def _send_item(change: fc.Change, ctx: fc.Context) -> fc.Change:
    """The material as the POS's item; a delete as it is."""
    if change.record is None:
        return change
    return replace(change, record=item(change.record))
