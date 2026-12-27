"""Documents a program posts through the write iFlow: sales orders and goods movements (decision 10, A9, A10).

A `POST` to `A_SalesOrder` or `A_MaterialDocumentHeader` sends the document's header with its
items in one body, as the ERP's deep insert (`to_Item`, `to_MaterialDocumentItem`), a sales order's
items each with its pricing conditions if any (`to_PricingElement`). It must send its sign-in's
security token, as a price's change does (writes.py), else 403. Every property of the header, of
each item and of each condition is checked first: known, required (a goods movement's
`ReferenceDocument` is optional), text within the ERP's length, a quantity above 0, an amount, a
currency, a date, a goods movement code; then each item's material must be a product ERP 1 holds,
in its base unit. Any refusal is 400 in the ERP's error object, and nothing of the document is
kept: a deep insert is one step. Else ERP 1 numbers the document in its posting range
(documents.py), its items 10, 20, ... (a sales order) or 1, 2, ... (a material document) and an
item's conditions 1, 2, ..., keeps the header as an entry it serves and each item and condition as
one it was sent, in one transaction of the state file (simulator-fixes, design decision 5), and
answers 201 with the document and its items, its address in `Location` and its version in `ETag`.
Called by iflows.py once the allow-list and the sign-in have passed.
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
    ItemPrices,
    ItemSet,
    ODataError,
    entity,
    held,
)
from fcon_simulator.erp.writes import Writer, csrf_refusal, has_security_token, json_body, plain_value
from fcon_simulator.kit import MAX_ENTRIES, Entry, NotFound, Refusal, SystemState

MAX_ITEMS = 1000  # items of one document (design.md, Threats: limits on input)
MAX_QUANTITY = Decimal(10) ** 10  # a quantity below ten thousand million: the ERP's 13 digits, 3 of them places
QUANTITY_PLACES = 3
AMOUNT_PLACES = 2  # a pricing condition's rate, in its currency
CONDITION_TYPE_LENGTH = 4
GOODS_MOVEMENT_CODES = frozenset(f"0{code}" for code in range(1, 8))  # the ERP's 01 to 07; 03 is a goods issue


@dataclass(frozen=True)
class Posting:
    """What one kind of document takes in a POST, and how ERP 1 numbers it.

    `header` and `item` are the texts each must name, with the ERP's longest length; `optional` the
    header texts it may name; `date` the date a header may name (today when it does not);
    `quantity` and `unit` an item's; `codes` the header texts held to a set of values. `numbers` is
    the posting range, `item_step` what its items are numbered by, `year` the header field that
    takes the date's year, if any.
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
    optional: Mapping[str, int] = field(default_factory=dict[str, int])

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
    optional={"ReferenceDocument": 16},  # the ERP's reference document: the bill a goods movement comes from
)
PRICE_FIELDS = frozenset({"ConditionType", "ConditionRateValue", "ConditionCurrency"})  # what a condition may send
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
            _check_material(state, posting, line.values)
        _check_room(state, posting, lines)
        document, items, prices = _numbered(state, posting, header, lines)
        with state.changes():  # the document, its items and their conditions are in the state file whole, or not at all
            state.add(entity_set.kind.name, document)
            kept = [state.receive(posting.items.kind.name, item) for item in items]
            for price in prices:
                state.receive(cast(ItemPrices, posting.items.prices).kind.name, price)
        one = held(state, entity_set.kind, str(document[entity_set.kind.key]))
    answer = entity(entity_set, one, base, items=kept)
    location = cast(dict[str, str], answer["__metadata"])["uri"]
    return JSONResponse({"d": answer}, status_code=201, headers={"Location": location, "ETag": one.version})


def _header(posting: Posting, body: Mapping[str, object]) -> dict[str, object]:
    """The header's properties, checked: each known and required one present; the date a day."""
    set_name = posting.entity_set.name
    allowed = {*posting.header, *posting.optional, posting.date, posting.items.navigation}
    numbered = {field.name for field in posting.entity_set.kind.fields} - allowed
    for name in body:
        if name in numbered:
            raise ODataError(400, f"{name} is given by ERP 1: leave it out of the {set_name}.")
        if name not in allowed:
            raise ODataError(400, f"{set_name} has no property {name!r}.")
    header: dict[str, object] = {name: _text(name, body.get(name), length) for name, length in posting.header.items()}
    header |= {name: _text(name, body[name], length) for name, length in posting.optional.items() if name in body}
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


@dataclass(frozen=True)
class Line:
    """An item as a POST sends it, checked: its properties, and its pricing conditions (none for a goods movement)."""

    values: dict[str, object]
    prices: list[dict[str, object]]


def _item(posting: Posting, body: Mapping[str, object]) -> Line:
    """An item's properties, checked: its texts, its quantity, its unit, its pricing conditions; any other property refused."""
    items = posting.items
    allowed = {*posting.item, posting.quantity, posting.unit}
    if items.prices is not None:
        allowed.add(items.prices.navigation)
    for name in body:
        if name in items.key_names:
            raise ODataError(400, f"{name} is given by ERP 1: leave it out of the {items.name}.")
        if name not in allowed:
            raise ODataError(400, f"{items.name} has no property {name!r}.")
    item: dict[str, object] = {name: _text(name, body.get(name), length) for name, length in posting.item.items()}
    item[posting.quantity] = _quantity(posting.quantity, body.get(posting.quantity))
    item[posting.unit] = _text(posting.unit, body.get(posting.unit), UNIT_LENGTH)
    prices = [] if items.prices is None else _prices(items.prices, body.get(items.prices.navigation, []))
    return Line(item, prices)


def _prices(prices: ItemPrices, sent: object) -> list[dict[str, object]]:
    """An item's pricing conditions, each checked: its condition type, its rate, its currency; any other property refused."""
    if not isinstance(sent, list) or not all(isinstance(one, dict) for one in cast(list[object], sent)):
        raise ODataError(400, f"Each item's {prices.navigation} must be a list of JSON objects.")
    checked: list[dict[str, object]] = []
    for one in cast(list[dict[str, object]], sent):
        for name in one:
            if name not in PRICE_FIELDS:
                raise ODataError(400, f"{prices.name} has no property {name!r}.")
        checked.append(
            {
                "ConditionType": _text("ConditionType", one.get("ConditionType"), CONDITION_TYPE_LENGTH),
                "ConditionRateValue": _amount("ConditionRateValue", one.get("ConditionRateValue")),
                "ConditionCurrency": plain_value("ConditionCurrency", "text", one.get("ConditionCurrency")),
            }
        )
    return checked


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
    refused = ODataError(400, f"{name} must be a number above 0 with at most 3 decimal places, not {value!r}.")
    quantity = _decimal(name, value, QUANTITY_PLACES, refused)
    if not 0 < quantity < MAX_QUANTITY:
        raise refused
    return str(quantity)


def _amount(name: str, value: object) -> str:
    """An amount, sent as text ("340.00") or a number: below MAX_QUANTITY either way, at most 2 decimal places."""
    refused = ODataError(400, f"{name} must be a number with at most 2 decimal places, not {value!r}.")
    amount = _decimal(name, value, AMOUNT_PLACES, refused)
    if not abs(amount) < MAX_QUANTITY:
        raise refused
    return str(amount)


def _decimal(name: str, value: object, places: int, refused: ODataError) -> Decimal:
    """A number sent as text or a JSON number, to `places` decimal places; `refused` raised for one it is not, or with more places."""
    if value is None:
        raise ODataError(400, f"{name} is required.")
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise refused
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        raise refused from None
    exact = Decimal(1).scaleb(-places)
    try:
        quantized = number.quantize(exact)
    except InvalidOperation:  # too many digits for the context: no quantity or price ERP 1 keeps
        raise refused from None
    if not number.is_finite() or number != quantized:
        raise refused
    return quantized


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


def _check_room(state: SystemState, posting: Posting, lines: Sequence[Line]) -> None:
    """Refuse a document when its kind, or the kind its items or their prices are kept as, has no room for it (the lock is held)."""
    kind = posting.entity_set.kind
    sent = [(posting.items.kind, len(lines))]
    if posting.items.prices is not None:
        sent.append((posting.items.prices.kind, sum(len(line.prices) for line in lines)))
    full = kind if state.is_full(kind.name) else None
    for sent_kind, count in sent:
        if full is None and len(state.received(sent_kind.name)) + count > MAX_ENTRIES:
            full = sent_kind
    if full is not None:
        raise ODataError(400, f"{full.label} are full: a simulated system holds at most {MAX_ENTRIES} of a kind.")


def _numbered(
    state: SystemState, posting: Posting, header: Mapping[str, object], lines: Sequence[Line]
) -> tuple[Entry, list[dict[str, object]], list[dict[str, object]]]:
    """The document, its items and their prices as kept, numbered (the lock is held).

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
        {"number": next_number + place, **document_key, item_field: str((place + 1) * posting.item_step), **line.values}
        for place, line in enumerate(lines)
    ]
    return entry, kept, _numbered_prices(state, posting, kept, lines)


def _numbered_prices(
    state: SystemState, posting: Posting, items: Sequence[Mapping[str, object]], lines: Sequence[Line]
) -> list[dict[str, object]]:
    """The pricing conditions of the numbered `items`, as kept: each with its item's key, counted 1, 2, ... per item."""
    prices = posting.items.prices
    if prices is None:
        return []
    sent = state.received(prices.kind.name)
    next_number = int(sent[-1]["number"]) + 1 if sent else 1
    kept: list[dict[str, object]] = []
    for item, line in zip(items, lines, strict=True):
        item_key = {name: item[name] for name in prices.key_names[:-1]}
        for counter, price in enumerate(line.prices, start=1):
            kept.append({"number": next_number + len(kept), **item_key, prices.key_names[-1]: str(counter), **price})
    return kept
