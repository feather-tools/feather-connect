"""the ERP's OData V2 JSON, as ERP 1 answers and reads it (design decisions 2 and 10, A2 to A4, A9, A10).

Its entity sets (products, prices and their condition records, and the documents a program posts:
sales orders and material documents, each with its items), each entity with `__metadata` and its
change time (a condition record its creation day instead, and SAP's day count to filter on),
dates as `/Date(ms)/` (dates.py), versions (the ETag), keys in a path, the ERP's error object, and the query options
a read takes: `$filter` and `$orderby` (parsed by filters.py), `$expand` of a document's items or
of the related records built from a flat entry (related.py, issue 124). Holds no state: it reads
each entry, its change time, its revision and a document's items from the system's state.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import cast
from urllib.parse import quote

from fastapi.responses import JSONResponse

from fcon_simulator.erp.creation import created_at
from fcon_simulator.erp.dates import odata_date, odata_time
from fcon_simulator.erp.documents import (
    MATERIAL_DOCUMENT_ITEMS,
    MATERIAL_DOCUMENTS,
    SALES_ORDER_ITEM_PRICES,
    SALES_ORDER_ITEMS,
    SALES_ORDERS,
)
from fcon_simulator.erp.filters import Comparison, FilterError, ValueKind, parse_filter, parse_order
from fcon_simulator.erp.kinds import PRICES, PRODUCTS
from fcon_simulator.erp.related import (
    CONDITION_RECORD_FIXED,
    CONDITION_RECORD_RELATED,
    PRICE_RELATED,
    PRODUCT_RELATED,
    Related,
)
from fcon_simulator.kit import Entry, EntryKind, NotFound, SystemState

type Item = Mapping[str, object]  # a document's item as served: as kept, with its prices when a read expands them

SERVICES = "sap/opu/odata/sap/"  # where the ERP's OData V2 services are, under each iFlow
CHANGE_TIME = "LastChangeDateTime"  # the change time each entity carries, kept by the simulator
CREATION_DATE = "CreationDate"  # a product's creation day, and a condition record's, which carries it instead
DAYS_SINCE_CHANGE = "NumberOfDaysSinceLastChange"  # SAP's day count on a condition record, to filter on only
NEVER_CHANGED = -1  # the day count of a condition record never changed since it was made
MAX_PAGE = 10_000  # the largest $top and $skip taken (design.md, Threats: limits on input)
PAGE_NUMBER = re.compile(r"[0-9]{1,6}")
LIST_OPTIONS = frozenset({"$format", "$filter", "$orderby", "$top", "$skip", "$inlinecount", "$select", "$expand"})
ENTITY_OPTIONS = frozenset({"$format", "$select", "$expand"})
QUOTED_KEY = re.compile(r"'((?:[^']|'')*)'")  # a key alone, quoted, a quote in it doubled
NAMED_KEY_PART = re.compile(r"([A-Za-z][A-Za-z0-9_]*)='((?:[^']|'')*)'(,|$)")  # one field of a key of several


class ODataError(Exception):
    """A call ERP 1 refuses: answered with `status` and the ERP's error object saying what is wrong."""

    def __init__(self, status: int, message: str, headers: Mapping[str, str] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.headers = headers

    def answer(self) -> JSONResponse:
        """The refusal as the ERP answers it."""
        return error_answer(self.status, str(self), self.headers)


def error_answer(status: int, message: str, headers: Mapping[str, str] | None = None) -> JSONResponse:
    """The ERP's OData V2 error object, `{"error": {"code", "message": {"lang", "value"}}}`, with `status`."""
    body = {"error": {"code": f"FCON/{status}", "message": {"lang": "en", "value": message}}}
    return JSONResponse(body, status_code=status, headers=headers)


@dataclass(frozen=True)
class ItemPrices:
    """An item's pricing conditions: their entity set, the navigation from the item, the received kind they are kept as.

    `key_names` are the fields of a condition's key, its item's first. A program reads them only
    with their document, expanding `<items>/<navigation>` (sap-s4-cpi-writes, design decision 9).
    """

    name: str
    navigation: str
    kind: EntryKind
    key_names: tuple[str, ...]


@dataclass(frozen=True)
class ItemSet:
    """A document's items: their entity set, the navigation that reaches them, the received kind they are kept as.

    `key_names` are the fields of an item's key, its document's first; a program reads items only
    with their document (`$expand`), so the iFlows pass no path to the item set itself. `prices`
    are each item's pricing conditions, for a set whose items take them (a sales order's).
    """

    name: str
    navigation: str
    kind: EntryKind
    key_names: tuple[str, ...]
    prices: ItemPrices | None = None

    @property
    def prices_path(self) -> str | None:
        """What `$expand` names to read each item's prices: `to_Item/to_PricingElement`; None for items without prices."""
        return None if self.prices is None else f"{self.navigation}/{self.prices.navigation}"


@dataclass(frozen=True)
class EntitySet:
    """One of the ERP's entity sets the iFlows pass: its service, its name, the kind of entry it holds.

    `key_names` are the fields of its key in a path when there are several (a material document's
    year and number); else the kind's key alone. `items` are a document's items: a set with items
    is posted (`POST`), one without is changed (`PATCH`). `related` are the related records built
    from its flat entries (related.py), and `hidden` the fields of its kind kept only to build
    them from (a product's barcode): never served at the top level. A set without `change_time`
    (SAP's condition record) carries its creation day instead of its change time, and a filter may
    ask its day count (DAYS_SINCE_CHANGE). One that `says_creation` (a product) carries both times.
    """

    service: str
    name: str
    kind: EntryKind
    key_names: tuple[str, ...] = ()
    items: ItemSet | None = None
    related: Related | None = None
    hidden: frozenset[str] = frozenset()
    change_time: bool = True
    says_creation: bool = False

    @property
    def compared(self) -> dict[str, ValueKind]:
        """The fields a filter or an order may name, by kind: its served fields and the change time (or day count)."""
        served: dict[str, ValueKind] = {
            field.name: field.kind for field in self.kind.fields if field.name not in self.hidden
        }
        if not self.change_time:
            return {**served, CREATION_DATE: "date", DAYS_SINCE_CHANGE: "integer"}
        made: dict[str, ValueKind] = {CREATION_DATE: "date"} if self.says_creation else {}
        return {**served, CHANGE_TIME: "time", **made}

    @property
    def expansions(self) -> frozenset[str]:
        """The navigations `$expand` may name: a document's items, or the related records it builds."""
        related = frozenset[str]() if self.related is None else self.related.paths
        if self.items is None:
            return related
        prices = self.items.prices_path
        return related | {self.items.navigation} | (set[str]() if prices is None else {prices})

    @property
    def path(self) -> str:
        """Its path under an iFlow: `sap/opu/odata/sap/<service>/<name>`."""
        return f"{SERVICES}{self.service}/{self.name}"

    @property
    def type_name(self) -> str:
        """Its entities' type, as `__metadata` names it."""
        return f"{self.service}.{self.name}Type"

    @property
    def keys(self) -> tuple[str, ...]:
        """The fields of its key in a path."""
        return self.key_names or (self.kind.key,)


PRODUCT_SET = EntitySet(
    "API_PRODUCT_SRV",
    "A_Product",
    PRODUCTS,
    related=PRODUCT_RELATED,
    hidden=frozenset({"GlobalTradeItemNumber", "SalesAreas", "TaxClassification"}),
    says_creation=True,
)
PRICE_SET = EntitySet("API_SLSPRICINGCONDITIONRECORD_SRV", "A_SlsPrcgCndnRecdValidity", PRICES, related=PRICE_RELATED)
CONDITION_RECORD_SET = EntitySet(  # each price's condition record: its amount, its validity under it
    "API_SLSPRICINGCONDITIONRECORD_SRV",
    "A_SlsPrcgConditionRecord",
    PRICES,
    related=CONDITION_RECORD_RELATED,
    hidden=frozenset(
        {
            "Material",
            "SalesOrganization",
            "DistributionChannel",
            "Customer",
            "ConditionValidityStartDate",
            "ConditionValidityEndDate",
        }
    ),
    change_time=False,
)
SALES_ORDER_SET = EntitySet(
    "API_SALES_ORDER_SRV",
    "A_SalesOrder",
    SALES_ORDERS,
    items=ItemSet(
        "A_SalesOrderItem",
        "to_Item",
        SALES_ORDER_ITEMS,
        ("SalesOrder", "SalesOrderItem"),
        prices=ItemPrices(
            "A_SalesOrderItemPrElement",
            "to_PricingElement",
            SALES_ORDER_ITEM_PRICES,
            ("SalesOrder", "SalesOrderItem", "PricingProcedureCounter"),
        ),
    ),
)
MATERIAL_DOCUMENT_SET = EntitySet(
    "API_MATERIAL_DOCUMENT_SRV",
    "A_MaterialDocumentHeader",
    MATERIAL_DOCUMENTS,
    key_names=("MaterialDocumentYear", "MaterialDocument"),
    items=ItemSet(
        "A_MaterialDocumentItem",
        "to_MaterialDocumentItem",
        MATERIAL_DOCUMENT_ITEMS,
        ("MaterialDocumentYear", "MaterialDocument", "MaterialDocumentItem"),
    ),
)
ENTITY_SETS = {
    entity_set.path: entity_set
    for entity_set in (PRODUCT_SET, PRICE_SET, CONDITION_RECORD_SET, SALES_ORDER_SET, MATERIAL_DOCUMENT_SET)
}


def version(revision: int, changed_at: datetime) -> str:
    """An entity's version (ETag): its revision and its change time, to the microsecond (design decision 4).

    The revision tells apart two changes at the same clock time; the time, a version read before a reset.
    """
    return f'W/"{revision}@{changed_at.astimezone(UTC).isoformat(timespec="microseconds")}"'


def key_literal(key: str) -> str:
    """A key as OData writes it in a path: quoted, a quote in it doubled ('O''Brien')."""
    return "'" + key.replace("'", "''") + "'"


def path_key(names: tuple[str, ...], entry: Mapping[str, object], literal: Callable[[str], str] = key_literal) -> str:
    """The key of `entry` as OData writes it in parentheses: `'FG-1001'` alone, else `Name='...',Name='...'`.

    Each value is written by `literal`: as it reads (key_literal), or as a link carries it (link_literal).
    """
    if len(names) == 1:
        return literal(str(entry[names[0]]))
    return ",".join(f"{name}={literal(str(entry[name]))}" for name in names)


def link_literal(key: str) -> str:
    """A key as a link writes it in a path: quoted, a quote in it doubled, then percent-encoded inside the quotes.

    So a key holding `#`, `%`, `?` or a space leads back to its entity; the server decodes the path
    before key_in_path reads it, so nothing more is decoded there.
    """
    return "'" + quote(key.replace("'", "''"), safe="") + "'"


def key_in_path(entity_set: EntitySet, literal: str) -> dict[str, str]:
    """The key a path names in parentheses, field by field; an ODataError (400) when it is not one of `entity_set`'s.

    A key of one field is quoted alone (`'FG-1001'`) or named (`Product='FG-1001'`); a key of
    several names each of its fields once, in any order.
    """
    names = entity_set.keys
    alone = QUOTED_KEY.fullmatch(literal)
    if alone is not None and len(names) == 1:
        return {names[0]: alone.group(1).replace("''", "'")}
    named = _named_key(literal)
    if named is not None and sorted(named) == sorted(names):
        return named
    if len(names) == 1:
        raise ODataError(400, "The key must be a quoted text, such as ('FG-1001').")
    example = ",".join(f"{name}='...'" for name in names)
    raise ODataError(400, f"The key must name {' and '.join(names)}, such as ({example}).")


def _named_key(literal: str) -> dict[str, str] | None:
    """The fields a key of named fields gives (`A='1',B='2'`), or None when it is not one (a field twice too)."""
    values: dict[str, str] = {}
    rest = literal
    while (found := NAMED_KEY_PART.match(rest)) is not None and found.group(1) not in values:
        values[found.group(1)] = found.group(2).replace("''", "'")
        rest = rest[found.end() :]
        if not found.group(3):
            return values
    return None


@dataclass(frozen=True)
class Held:
    """An entry as ERP 1 holds it: its values, when it last changed, its revision, when it was made."""

    entry: Entry
    changed_at: datetime
    revision: int
    created_at: datetime

    @property
    def version(self) -> str:
        """Its version (ETag)."""
        return version(self.revision, self.changed_at)


def held(state: SystemState, kind: EntryKind, key: str) -> Held:
    """The entry of `kind` whose key is `key`, as held, or an ODataError (404) when it is not held."""
    with state.lock:
        try:
            changed_at = state.changed_at(kind.name, key)
            made = created_at(state, kind.name, key, changed_at)
            return Held(state.entry(kind.name, key), changed_at, state.revision(kind.name, key), made)
        except NotFound as missing:
            raise ODataError(404, str(missing)) from None


def served_at(state: SystemState, entity_set: EntitySet, key: Mapping[str, str]) -> Held:
    """The entity `key` names (key_in_path) as a read of it alone serves it, or an ODataError (404).

    The data faults apply as to a list, but for duplicated entries (`SystemState.served_one`):
    404 when it is not held, is held back while late rows are on, or has another of its key's fields.
    """
    kind = entity_set.kind
    with state.lock:
        try:
            one = served_as_held(state, kind, state.served_one(kind.name, key[kind.key]))
        except NotFound as missing:
            raise ODataError(404, str(missing)) from None
    if any(str(one.entry.get(name)) != value for name, value in key.items()):
        raise ODataError(404, f"{kind.label} hold no {path_key(entity_set.keys, key)}.")
    return one


def items_by_document(state: SystemState, items: ItemSet) -> dict[tuple[str, ...], list[Entry]]:
    """The items ERP 1 was sent of each document, by the document's key (its fields of the items' key), in order."""
    document_key = items.key_names[:-1]
    by_document: dict[tuple[str, ...], list[Entry]] = {}
    for item in state.received(items.kind.name):
        by_document.setdefault(tuple(str(item[name]) for name in document_key), []).append(item)
    return by_document


def with_prices(
    state: SystemState, prices: ItemPrices, by_document: Mapping[tuple[str, ...], list[Entry]]
) -> dict[tuple[str, ...], list[Item]]:
    """`by_document`'s items, each with the pricing conditions ERP 1 was sent of it under the prices' navigation, in order."""
    item_key = prices.key_names[:-1]
    by_item: dict[tuple[str, ...], list[Entry]] = {}
    for price in state.received(prices.kind.name):
        by_item.setdefault(tuple(str(price[name]) for name in item_key), []).append(price)
    return {
        document: [
            {**item, prices.navigation: by_item.get(tuple(str(item[name]) for name in item_key), [])} for item in items
        ]
        for document, items in by_document.items()
    }


def items_of(entity_set: EntitySet, entry: Entry, by_document: Mapping[tuple[str, ...], Sequence[Item]]) -> list[Item]:
    """The items of the document `entry` among `by_document` (items_by_document)."""
    return list(by_document.get(tuple(str(entry.get(name)) for name in entity_set.keys), []))


def served_as_held(state: SystemState, kind: EntryKind, served: Entry) -> Held:
    """An entry of `kind` as a read serves it (with the data faults on), with its change time and revision."""
    key = str(served[kind.key])
    changed_at = state.changed_at(kind.name, key)
    return Held(served, changed_at, state.revision(kind.name, key), created_at(state, kind.name, key, changed_at))


def compared_values(entity_set: EntitySet, one: Held, today: date) -> dict[str, object]:
    """An entity's fields as a filter and an order see them: as held, and its change time, or its creation day and day count.

    The day count is SAP's: NEVER_CHANGED for an entity not changed since it was made, else the
    whole days in UTC from its last change to `today`.
    """
    created_on = one.created_at.astimezone(UTC).date().isoformat()
    if entity_set.change_time:
        return {**one.entry, CHANGE_TIME: one.changed_at, CREATION_DATE: created_on}
    changed_on = one.changed_at.astimezone(UTC).date()
    days = NEVER_CHANGED if one.changed_at == one.created_at else (today - changed_on).days
    return {**one.entry, CREATION_DATE: created_on, DAYS_SINCE_CHANGE: days}


@dataclass(frozen=True)
class EntityQuery:
    """What a read of one entity asks: which fields, and which navigations (a document's items, related records)."""

    select: frozenset[str] | None = None
    expand: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ListQuery(EntityQuery):
    """What a read of a list asks: its entities' fields and navigations, which entities, in what order, which page, whether to count.

    `where` are the filter's comparisons; `order` the fields it is sorted by (none: by key).
    """

    where: tuple[Comparison, ...] = ()
    order: tuple[str, ...] = ()
    top: int | None = None
    skip: int = 0
    with_count: bool = False


def entity(
    entity_set: EntitySet,
    held: Held,
    base: str,
    query: EntityQuery = EntityQuery(),
    items: Sequence[Item] | None = None,
) -> dict[str, object]:
    """An entry as an OData V2 entity under the iFlow at `base`: `__metadata`, its fields, its change time.

    With `items`, a document's items too, under its navigation (`{"results": [...]}`), and the
    related records the query expands. With the query's `select`, only the fields and the
    navigations it names (and `__metadata`).
    """
    entry, changed_at = held.entry, held.changed_at
    dates = {field.name for field in entity_set.kind.fields if field.kind == "date"}
    values: dict[str, object] = {
        name: odata_date(str(value)) if name in dates else value
        for name, value in entry.items()
        if name not in entity_set.hidden
    }
    if entity_set.change_time:
        values[CHANGE_TIME] = odata_time(changed_at)
    else:  # a condition record
        values.update(CONDITION_RECORD_FIXED)
    if entity_set.says_creation or not entity_set.change_time:
        values[CREATION_DATE] = odata_date(held.created_at.astimezone(UTC).date().isoformat())
    if entity_set.items is not None and items is not None:
        values[entity_set.items.navigation] = {
            "results": [item_entity(entity_set.service, entity_set.items, item, base) for item in items]
        }
    if entity_set.related is not None:
        values.update(entity_set.related.build(entry, base, query.expand))
    if query.select is not None:
        values = {name: value for name, value in values.items() if name in query.select}
    metadata = {
        "uri": f"{base}{entity_set.path}({path_key(entity_set.keys, entry, link_literal)})",
        "type": entity_set.type_name,
        "etag": held.version,
    }
    return {"__metadata": metadata, **values}


def item_entity(service: str, items: ItemSet, item: Item, base: str) -> dict[str, object]:
    """A document's item as an OData V2 entity of `service`: `__metadata` and its fields, without the number it was kept under.

    An item given its prices (with_prices) holds them under their navigation, each an entity too.
    """
    values = _sub_entity(service, items, item, base)
    prices = items.prices
    if prices is not None and prices.navigation in item:
        given = cast(list[Entry], item[prices.navigation])
        values[prices.navigation] = {"results": [_sub_entity(service, prices, price, base) for price in given]}
    return values


def _sub_entity(service: str, sub: ItemSet | ItemPrices, kept: Item, base: str) -> dict[str, object]:
    """An entry kept as one ERP 1 was sent (an item, a price) as an entity of `sub`'s set, without its number or navigations."""
    uri = f"{base}{SERVICES}{service}/{sub.name}({path_key(sub.key_names, kept, link_literal)})"
    metadata = {"uri": uri, "type": f"{service}.{sub.name}Type"}
    plain = {field: value for field, value in kept.items() if field != sub.kind.key and not isinstance(value, list)}
    return {"__metadata": metadata, **plain}


def list_query(options: Mapping[str, str], entity_set: EntitySet) -> ListQuery:
    """The query options of a read of a list, checked; any other option is an ODataError (400) naming it."""
    _only(options, LIST_OPTIONS)
    top = options.get("$top")
    kinds, label = entity_set.compared, entity_set.kind.label
    try:
        where = parse_filter(options["$filter"], kinds, label) if "$filter" in options else ()
        order = parse_order(options["$orderby"], kinds, label) if "$orderby" in options else ()
    except FilterError as error:
        raise ODataError(400, str(error)) from None
    return ListQuery(
        select=_select(options, entity_set),
        expand=_expand(options, entity_set),
        where=where,
        order=order,
        top=None if top is None else _page_number("$top", top),
        skip=_page_number("$skip", options.get("$skip", "0")),
        with_count=_with_count(options.get("$inlinecount", "none")),
    )


def entity_query(options: Mapping[str, str], entity_set: EntitySet) -> EntityQuery:
    """The query options of a read of one entity, checked: $format, $select and $expand; any other is refused."""
    _only(options, ENTITY_OPTIONS)
    return EntityQuery(_select(options, entity_set), _expand(options, entity_set))


def _only(options: Mapping[str, str], allowed: frozenset[str]) -> None:
    """Refuse an option not in `allowed`, and any $format but json."""
    for name in options:
        if name not in allowed:
            raise ODataError(400, f"The query option {name} is not supported here.")
    if options.get("$format", "json") != "json":
        raise ODataError(400, "Only $format=json is answered here.")


def _page_number(name: str, text: str) -> int:
    """$top or $skip, a whole number from 0 to MAX_PAGE."""
    if not PAGE_NUMBER.fullmatch(text) or int(text) > MAX_PAGE:
        raise ODataError(400, f"{name} must be a whole number from 0 to {MAX_PAGE}, not {text!r}.")
    return int(text)


def _with_count(text: str) -> bool:
    """Whether $inlinecount asks for the count of every match."""
    if text not in ("allpages", "none"):
        raise ODataError(400, f"$inlinecount must be allpages or none, not {text!r}.")
    return text == "allpages"


def _expand(options: Mapping[str, str], entity_set: EntitySet) -> frozenset[str]:
    """The navigations $expand names, a comma list, each one the set's expansions; none when it names none."""
    text = options.get("$expand")
    if text is None:
        return frozenset()
    allowed = entity_set.expansions  # every set the iFlows pass has some
    named = frozenset(name.strip() for name in text.split(",") if name.strip())
    unknown = sorted(named - allowed)
    if unknown:
        raise ODataError(400, f"$expand can only name {', '.join(sorted(allowed))}, not {unknown[0]!r}.")
    return named


def _select(options: Mapping[str, str], entity_set: EntitySet) -> frozenset[str] | None:
    """The fields $select names, each a field of the set's kind, the change time or its items' navigation; None when it names none."""
    text = options.get("$select")
    if text is None:
        return None
    kind = entity_set.kind
    names = frozenset(name.strip() for name in text.split(",") if name.strip())
    known = set(entity_set.compared) - {DAYS_SINCE_CHANGE}
    known |= {path.split("/")[0] for path in entity_set.expansions}
    unknown = sorted(names - known)
    if unknown:
        raise ODataError(400, f"{kind.label} have no field {unknown[0]!r} to select.")
    return names
