"""The operations "sales_orders" and "goods_movements": each sale posted once into SAP as a document (sap-s4-cpi-writes).

A record is the SAP document in SAP's names, its items under their navigation (design decision 1);
the connector checks only the shape it needs and sets the document's reference to the sale's id,
the change's key with its split index when it was split (`INV-000001`, `INV-000001#1`), so SAP's
users find the sale by its number (decision 3). One `ODataClient` posts a block through the
write entry point, fetching SAP's security token once (decision 2). A change the hub knows SAP's
number of is refused, an upsert or a delete alike; a delete never posted is already current
(decision 4). SAP's 400, 404, 409 or 422 refuses that change; any other refusal fails the block
(decision 5). The destination id is the sales order's number, or the material document's
`<year>/<number>`. "Search first": `find` looks a maybe-sent sale up by its reference. No token,
cookie or record value reaches a log line or a reason, only SAP's own message, cut to 300.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import ClassVar, cast

from fcon_connector_sap_s4_cpi.odata import ODataClient, Row
from fcon_connector_sap_s4_cpi.refusals import CUT, refused, saps_message, who_answered
from fcon_sdk.boundary.web import WebAnswer
from fcon_sdk.changes import Change, ChangeBlock, Fail, Outcome, Outcomes
from fcon_sdk.connectors import Context, Destination, RepeatSafe

MAX_ITEMS = 1000  # items of one document (design.md, Threats: limits on input)
CHANGE_REFUSED = frozenset({400, 404, 409, 422})  # SAP's refusals of one document, not of the call (design decision 5)


@dataclass(frozen=True)
class Document:
    """What one operation posts: SAP's entity set, its items' navigation, its reference, its number, its names in reasons.

    `reference` is the field the sale's id goes in, holding at most `reference_length` characters,
    called `reference_label` in a reason; `keys` the fields of SAP's number, joined by `/` in the
    destination id; `label` and `plural` name one document and the documents ("sales order",
    "sales orders"), and `posting` the documents posted ("the goods movements").
    """

    path: str
    items: str
    reference: str
    reference_length: int
    reference_label: str
    keys: tuple[str, ...]
    label: str
    plural: str
    posting: str


SALES_ORDER = Document(
    path="sap/opu/odata/sap/API_SALES_ORDER_SRV/A_SalesOrder",
    items="to_Item",
    reference="PurchaseOrderByCustomer",
    reference_length=35,
    reference_label="customer reference",
    keys=("SalesOrder",),
    label="sales order",
    plural="sales orders",
    posting="the sales orders",
)
MATERIAL_DOCUMENT = Document(
    path="sap/opu/odata/sap/API_MATERIAL_DOCUMENT_SRV/A_MaterialDocumentHeader",
    items="to_MaterialDocumentItem",
    reference="ReferenceDocument",
    reference_length=16,
    reference_label="reference document",
    keys=("MaterialDocumentYear", "MaterialDocument"),
    label="material document",
    plural="material documents",
    posting="the goods movements",
)


class Poster(Destination):
    """Posts each change of a block as one SAP document, its `document`; a subclass names which."""

    repeat_safe: ClassVar[RepeatSafe | None] = "search_first"
    document: ClassVar[Document]

    def write(self, ctx: Context, block: ChangeBlock) -> Outcomes:
        """Posts the block's changes in order, through one client; raises `Fail` for a refusal of the call, not the change."""
        client = ODataClient(ctx, f"posting {self.document.posting}", "write")
        ctx.log.info(
            "posting %d change(s) to %s, correlation id %s",
            len(block.changes),
            self.document.posting,
            client.correlation_id,
        )
        return Outcomes({change.change_id: self._outcome(client, change) for change in block.changes})

    def find(self, ctx: Context, change: Change) -> Outcome | None:
        """The document posted for a maybe-sent upsert, found by its reference: `applied` with SAP's number; None for none.

        A delete, or a sale the hub knows SAP's number of, is left for `write`, which never posts
        them. Raises `Fail` when SAP holds two documents for the sale, naming both.
        """
        document = self.document
        reference = reference_of(change.change_id)
        unposted = change.op == "delete" or change.dest_ids.get(change.change_id)
        if unposted or unpostable(document, change.record, change.change_id) is not None:
            return None  # `write` refuses it, or never posts it, without calling SAP
        client = ODataClient(ctx, f"looking up the {document.plural}", "write")
        query = {
            "$filter": f"{document.reference} eq '{reference.replace("'", "''")}'",
            "$top": "2",
            "$select": ",".join(document.keys),
        }
        numbers = [_number(client, document, row) for row in client.rows(document.path, query)]
        if len(numbers) > 1:
            raise Fail(
                f"SAP holds two {document.plural} for {reference}, {numbers[0]} and {numbers[1]}: "
                f"remove the one posted twice in SAP, or change its {document.reference_label} so it no longer names the sale, then retry"
            )
        return Outcome("applied", dest_id=numbers[0]) if numbers else None

    def _outcome(self, client: ODataClient, change: Change) -> Outcome:
        """The outcome of one change: refused or already current without calling SAP, else posted and judged."""
        document = self.document
        posted_as = change.dest_ids.get(change.change_id)
        if posted_as:
            return Outcome("refused", reason=f"posted as {document.label} {posted_as}: change or cancel it in SAP")
        if change.op == "delete":
            return Outcome("already_current")  # SAP holds nothing to remove
        reference = reference_of(change.change_id)
        problem = unpostable(document, change.record, change.change_id)
        if problem is not None:
            return Outcome("refused", reason=problem)
        record = cast(Mapping[str, object], change.record)
        answer = client.post(document.path, {**record, document.reference: reference})
        return _judged(client, document, answer)


class SalesOrders(Poster):
    """The operation "sales_orders": each sale as a sales order with its items (`A_SalesOrder`, `to_Item`)."""

    document = SALES_ORDER


class GoodsMovements(Poster):
    """The operation "goods_movements": each sale as a goods movement (`A_MaterialDocumentHeader`)."""

    document = MATERIAL_DOCUMENT


def reference_of(change_id: str) -> str:
    """The document's reference for a change: its key alone (`INV-000001`), or with the piece's index when split (`#1`).

    The change id is the key and the split index (`INV-000001#0`); the first piece's index is left
    out, so a sale not split is found in SAP by its own number.
    """
    key, _, index = change_id.rpartition("#")
    return key if index == "0" else change_id


def unpostable(document: Document, record: object, change_id: str) -> str | None:
    """Why the connector can't post `record` as `document` for the change `change_id`, or None when it can.

    The reference must be found again exactly as it was sent: never blank or padded with spaces,
    which SAP trims, and never from a key holding `#`, which could give two sales one reference
    (`INV#1` unsplit, and the second piece of `INV`).
    Its values must be plain JSON, so one sale's odd value is refused alone.
    """
    reference = reference_of(change_id)
    if "#" in change_id.rpartition("#")[0]:
        return f"the sale's id {reference!r} holds a #, which the connector keeps for the pieces of a split sale"
    if not reference.strip() or reference != reference.strip():
        return f"SAP's {document.reference_label} can't hold the sale's id {reference!r}: blank or padded with spaces"
    if len(reference) > document.reference_length:
        return (
            f"SAP's {document.reference_label} holds at most {document.reference_length} characters: "
            f"{reference} has {len(reference)}"
        )
    if not isinstance(record, dict):
        return "the record is not an object"
    fields = cast(Mapping[str, object], record)
    if document.reference in fields:
        return f"the record sets {document.reference}, which the connector sets to the sale's id"
    items = fields.get(document.items)
    if not isinstance(items, list) or not items:
        return f"a {document.label} needs its items in {document.items}, one at least"
    if len(cast(list[object], items)) > MAX_ITEMS:
        return f"a {document.label} holds at most {MAX_ITEMS} items, not {len(cast(list[object], items))}"
    if not all(isinstance(item, dict) for item in cast(list[object], items)):
        return f"each item in {document.items} must be an object"
    try:  # a transform's Decimal, date or NaN would stop the whole block when it is sent
        json.dumps(fields, allow_nan=False)
    except (TypeError, ValueError) as err:
        return f"the record holds a value SAP's JSON can't carry: {err}"
    return None


def _judged(client: ODataClient, document: Document, answer: WebAnswer) -> Outcome:
    """The outcome SAP's answer to a post gives: applied with SAP's number, or refused with SAP's message.

    Raises `Fail` for any refusal but SAP's of the document itself, and for a success without SAP's number.
    """
    if 200 <= answer.status < 300:  # the success statuses
        found = client.json(answer)
        entity = cast(Mapping[str, object], found).get("d") if isinstance(found, dict) else None
        if not isinstance(entity, dict):
            raise Fail(f"the answer to {client.what} is not SAP's OData JSON")
        return Outcome("applied", dest_id=_number(client, document, cast(Row, entity)))
    if who_answered(answer) == "sap" and answer.status in CHANGE_REFUSED:
        message = saps_message(answer)
        return Outcome("refused", reason=f"SAP answered {answer.status}" if message is None else message[:CUT])
    raise refused(answer, client.what, "write")


def _number(client: ODataClient, document: Document, entity: Row) -> str:
    """SAP's number of a document in its answer, its key fields joined by `/`; raises `Fail` when one is missing."""
    parts = [entity.get(name) for name in document.keys]
    if not all(isinstance(part, str) and part for part in parts):
        raise Fail(f"the answer to {client.what} is not SAP's OData JSON")
    return "/".join(cast(list[str], parts))
