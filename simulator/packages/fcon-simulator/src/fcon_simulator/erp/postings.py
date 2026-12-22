"""Documents a program posts through the write iFlow: sales orders and goods movements (decision 10, A9, A10).

A `POST` to `A_SalesOrder` or `A_MaterialDocumentHeader` sends the document's header with its
items in one body, as the ERP's deep insert (`to_Item`, `to_MaterialDocumentItem`). It must send its
sign-in's security token, as a price's change does (writes.py), else 403. Every property of the
header and of each item is checked first: known, required, text within the ERP's length, a quantity
above 0, a date, a goods movement code; then each item's material must be a product ERP 1 holds,
in its base unit. Any refusal is 400 in the ERP's error object, and nothing of the document is
kept: a deep insert is one step. Else ERP 1 numbers the document in its posting range
(documents.py) and its items 10, 20, ... (a sales order) or 1, 2, ... (a material document),
keeps the header as an entry it serves and each item as one it was sent, in one transaction of the
state file (simulator-fixes, design decision 5), and answers 201 with the document and its items,
its address in `Location` and its version in `ETag`. Called by iflows.py once the allow-list and
the sign-in have passed.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, cast

from fastapi import Request, Response
from fastapi.responses import JSONResponse

from fcon_simulator.erp.documents import POSTED_DOCUMENTS, POSTED_ORDERS, NumberRange
from fcon_simulator.erp.kinds import PRODUCTS
from fcon_simulator.erp.odata import (
    MATERIAL_DOCUMENT_SET,
    SALES_ORDER_SET,
    EntitySet,
    ItemSet,
    ODataError,
    entity,
    held,
)
from fcon_simulator.erp.writes import Writer, csrf_refusal, has_security_token, json_body, plain_value
from fcon_simulator.kit import MAX_ENTRIES, Entry, NotFound, Refusal, SystemState

MAX_ITEMS = 1000  # items of one document (design.md, Threats: limits on input)
MAX_QUANTITY = Decimal(10) ** 10  # a quantity below ten thousand million: the ERP's 13 digits, 3 of them places
QUANTITY_PLACES = Decimal("0.001")
GOODS_MOVEMENT_CODES = frozenset(f"0{code}" for code in range(1, 8))  # the ERP's 01 to 07; 03 is a goods issue


@dataclass(frozen=True)
class Posting:
    """What one kind of document takes in a POST, and how ERP 1 numbers it.

    `header` and `item` are the texts each must name, with the ERP's longest length; `date` the date
    a header may name (today when it does not); `quantity` and `unit` an item's; `codes` the
    header texts held to a set of values. `numbers` is the posting range, `item_step` what its
    items are numbered by, `year` the header field that takes the date's year, if any.
    """

    entity_set: EntitySet
    header: Mapping[str, int]
    date: str
    item: Mapping[str, int]
    quantity: str
    unit: str
    numbers: NumberRange
    item_step: int
    year: str | None = None
    codes: Mapping[str, frozenset[str]] = field(default_factory=dict[str, frozenset[str]])

    @property
    def items(self) -> ItemSet:
        """The document's items: their navigation and the kind they are kept as."""
        return cast(ItemSet, self.entity_set.items)


SALES_ORDER_POSTING = Posting(
    SALES_ORDER_SET,
    header={
        "SalesOrderType": 4,
        "SalesOrganization": 4,
        "DistributionChannel": 2,
        "OrganizationDivision": 2,
        "SoldToParty": 10,
        "PurchaseOrderByCustomer": 35,
    },
    date="SalesOrderDate",
    item={"Material": 40},
    quantity="RequestedQuantity",
    unit="RequestedQuantityUnit",
    numbers=POSTED_ORDERS,
    item_step=10,
)
MATERIAL_DOCUMENT_POSTING = Posting(
    MATERIAL_DOCUMENT_SET,
    header={"GoodsMovementCode": 2},
    date="PostingDate",
    item={"Material": 40, "Plant": 4, "StorageLocation": 4, "GoodsMovementType": 3},
    quantity="QuantityInEntryUnit",
    unit="EntryUnit",
    numbers=POSTED_DOCUMENTS,
    item_step=1,
    year="MaterialDocumentYear",
    codes={"GoodsMovementCode": GOODS_MOVEMENT_CODES},
)
POSTINGS = {posting.entity_set.name: posting for posting in (SALES_ORDER_POSTING, MATERIAL_DOCUMENT_POSTING)}
UNIT_LENGTH = 3  # the ERP's units of measure


async def post(state: SystemState, writer: Writer, entity_set: EntitySet, request: Request, base: str) -> Response:
    """Make the document the POST `request` sends to `entity_set` (a deep insert), or refuse it whole."""
    if not has_security_token(state, writer, request):
        return csrf_refusal()
    posting = POSTINGS[entity_set.name]
    body = await json_body(request)
    header = _header(posting, body)
    lines = [_item(posting, one) for one in _item_bodies(posting, body)]
    with state.lock:
        for line in lines:
            _check_material(state, posting, line)
        _check_room(state, posting, len(lines))
        document, items = _numbered(state, posting, header, lines)
        with state.changes():  # the document and its items are in the state file whole, or not at all
            state.add(entity_set.kind.name, document)
            kept = [state.receive(posting.items.kind.name, item) for item in items]
        one = held(state, entity_set.kind, str(document[entity_set.kind.key]))
    answer = entity(entity_set, one, base, items=kept)
    location = cast(dict[str, str], answer["__metadata"])["uri"]
    return JSONResponse({"d": answer}, status_code=201, headers={"Location": location, "ETag": one.version})


def _header(posting: Posting, body: Mapping[str, object]) -> dict[str, object]:
    """The header's properties, checked: each known and required one present; the date a day."""
    set_name = posting.entity_set.name
    allowed = {*posting.header, posting.date, posting.items.navigation}
    numbered = {field.name for field in posting.entity_set.kind.fields} - allowed
    for name in body:
        if name in numbered:
            raise ODataError(400, f"{name} is given by ERP 1: leave it out of the {set_name}.")
        if name not in allowed:
            raise ODataError(400, f"{set_name} has no property {name!r}.")
    header: dict[str, object] = {name: _text(name, body.get(name), length) for name, length in posting.header.items()}
    for name, codes in posting.codes.items():
        if header[name] not in codes:
            raise ODataError(400, f"{name} must be one of {', '.join(sorted(codes))}, not {header[name]!r}.")
    if posting.date in body:
        header[posting.date] = _day(posting, body[posting.date])
    return header


def _item_bodies(posting: Posting, body: Mapping[str, object]) -> list[dict[str, Any]]:
    """The items the body sends under the navigation, as a list or as `{"results": [...]}`: 1 to MAX_ITEMS objects."""
    navigation = posting.items.navigation
    sent: object = body.get(navigation)
    if isinstance(sent, dict):
        sent = cast(dict[str, object], sent).get("results")
    if not isinstance(sent, list) or not sent:
        raise ODataError(400, f"A document needs its items in {navigation}: one at least.")
    items = cast(list[object], sent)
    if len(items) > MAX_ITEMS:
        raise ODataError(400, f"A document holds at most {MAX_ITEMS} items, not {len(items)}.")
    if not all(isinstance(item, dict) for item in items):
        raise ODataError(400, f"Each item in {navigation} must be a JSON object.")
    return cast(list[dict[str, Any]], items)


def _item(posting: Posting, body: Mapping[str, object]) -> dict[str, object]:
    """An item's properties, checked: its texts, its quantity and its unit; any other property refused."""
    items = posting.items
    allowed = {*posting.item, posting.quantity, posting.unit}
    for name in body:
        if name in items.key_names:
            raise ODataError(400, f"{name} is given by ERP 1: leave it out of the {items.name}.")
        if name not in allowed:
            raise ODataError(400, f"{items.name} has no property {name!r}.")
    item: dict[str, object] = {name: _text(name, body.get(name), length) for name, length in posting.item.items()}
    item[posting.quantity] = _quantity(posting.quantity, body.get(posting.quantity))
    item[posting.unit] = _text(posting.unit, body.get(posting.unit), UNIT_LENGTH)
    return item


def _text(name: str, value: object, length: int) -> str:
    """A text property: sent, text, not blank, at most `length` characters, without the spaces around it."""
    if value is None:
        raise ODataError(400, f"{name} is required.")
    if not isinstance(value, str):
        raise ODataError(400, f"{name} must be text, not {value!r}.")
    text = value.strip()
    if not text or len(text) > length:
        raise ODataError(400, f"{name} must be 1 to {length} characters, not {value!r}.")
    return text


def _quantity(name: str, value: object) -> str:
    """A quantity, sent as text ("2") or a number: above 0, below MAX_QUANTITY, at most 3 decimal places."""
    if value is None:
        raise ODataError(400, f"{name} is required.")
    refused = ODataError(400, f"{name} must be a number above 0 with at most 3 decimal places, not {value!r}.")
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise refused
    try:
        quantity = Decimal(str(value).strip())
    except InvalidOperation:
        raise refused from None
    if not quantity.is_finite() or not 0 < quantity < MAX_QUANTITY or quantity != quantity.quantize(QUANTITY_PLACES):
        raise refused
    return str(quantity.quantize(QUANTITY_PLACES))


def _day(posting: Posting, value: object) -> str:
    """The date a header names, sent as /Date(ms)/ or an ISO day, as an ISO day."""
    day = plain_value(posting.date, "date", value)
    try:
        return str(posting.entity_set.kind.field(posting.date).parse(day))
    except Refusal:
        raise ODataError(400, f"{posting.date} must be a date such as /Date(1801440000000)/, not {value!r}.") from None


def _check_material(state: SystemState, posting: Posting, item: Mapping[str, object]) -> None:
    """Refuse an item whose material ERP 1 does not hold as a product, or in a unit but its base unit (the lock is held)."""
    material = str(item["Material"])
    try:
        product = state.entry(PRODUCTS.name, material)
    except NotFound:
        raise ODataError(400, f"The material {material} does not exist or is not activated.") from None
    unit = item[posting.unit]
    if unit != product["BaseUnit"]:
        raise ODataError(400, f"Unit {unit} is not defined for material {material}.")


def _check_room(state: SystemState, posting: Posting, items: int) -> None:
    """Refuse a document when its kind, or the kind its items are kept as, has no room for it (the lock is held)."""
    kind = posting.entity_set.kind
    item_kind = posting.items.kind
    full = kind if state.is_full(kind.name) else None
    if full is None and len(state.received(item_kind.name)) + items > MAX_ENTRIES:
        full = item_kind
    if full is not None:
        raise ODataError(400, f"{full.label} are full: a simulated system holds at most {MAX_ENTRIES} of a kind.")


def _numbered(
    state: SystemState, posting: Posting, header: Mapping[str, object], lines: Sequence[Mapping[str, object]]
) -> tuple[Entry, list[dict[str, object]]]:
    """The document and its items as kept, numbered (the lock is held).

    The document's number is the next of its posting range after those held and those its items
    sent name, so a deleted document's number is not given again while its items are kept.
    """
    kind = posting.entity_set.kind
    items = posting.items
    sent = state.received(items.kind.name)
    number = posting.numbers.next_after([*state.keys(kind.name), *(str(item[kind.key]) for item in sent)])
    document: dict[str, object] = {**header, kind.key: number}
    document.setdefault(posting.date, state.clock().date().isoformat())
    if posting.year is not None:
        document[posting.year] = str(document[posting.date])[:4]
    entry = kind.parse(document)
    next_number = int(sent[-1]["number"]) + 1 if sent else 1
    document_key = {name: entry[name] for name in items.key_names[:-1]}
    item_field = items.key_names[-1]
    kept = [
        {"number": next_number + place, **document_key, item_field: str((place + 1) * posting.item_step), **line}
        for place, line in enumerate(lines)
    ]
    return entry, kept
