"""The items and prices POS 1 is sent: their kinds, and the item calls' rules (design decisions 4 and 5).

POS 1 takes one item a call. An item created or changed is kept as an entry of the received kind
`items`, and each change that carries a rate as one of `prices`; each entry is numbered as it
comes, so the control page shows one row per call. The items POS 1 holds are the latest entry
sent for each item_id, so a reset forgets them with what was sent. An item with a value POS 1
cannot use is refused alone (400, code 1001, naming the value) and not kept.
"""

import re
from collections.abc import Mapping
from decimal import Decimal

from fastapi import Request

from fcon_simulator.kit import Entry, EntryKind, Field, Refusal, SystemState, json_object
from fcon_simulator.pos.answers import INVALID_VALUE, NO_SUCH_ITEM, PosRefusal, invalid
from fcon_simulator.pos.scenarios import RECORD_REFUSED

FIRST_ITEM_ID = 460000000100001  # the item_id of the first item created after a reset (made up)
ITEM_FIELDS = ("name", "sku", "rate", "description", "unit")  # what a program may send of an item
NEW_ITEM_NEEDS = ("name", "sku", "rate")
CENTS = Decimal("0.01")  # a rate has at most two decimal places
RATE = re.compile(r"-?[0-9]+(\.[0-9]{1,2})?")  # a rate as written: ASCII digits, at most two places
MAX_RATE = Decimal(10) ** 12  # a rate below a million million: one POS 1 can hold


class OptionalText(Field):
    """A text field a program may leave out or send empty, kept as "" (the kit's text fields refuse it)."""

    def parse(self, value: object) -> str | int:
        """The empty text for nothing or blank text, else the text as the kit checks it."""
        if value is None or (isinstance(value, str) and not value.strip()):
            return ""
        return super().parse(value)


ITEMS_SENT = EntryKind(
    name="items",
    label="Items",
    key="number",
    fields=(
        Field("number", "No.", kind="integer"),
        Field("item_id", "Item ID"),
        Field("name", "Name"),
        Field("sku", "SKU"),
        Field("rate", "Rate", kind="decimal"),
        OptionalText("description", "Description"),
        OptionalText("unit", "Unit"),
    ),
)
PRICES_SENT = EntryKind(
    name="prices",
    label="Prices",
    key="number",
    fields=(
        Field("number", "No.", kind="integer"),
        Field("item_id", "Item ID"),
        Field("sku", "SKU"),
        Field("rate", "Rate", kind="decimal"),
    ),
)


async def item_body(request: Request, state: SystemState) -> dict[str, object]:
    """The item call's JSON object; refused when POS 1 cannot read it, or while `record-refused` hits."""
    try:
        body = await json_object(request)
    except Refusal:
        raise invalid("JSONString") from None
    if state.hits(RECORD_REFUSED.name):
        raise invalid("name")
    return body


def create_item(state: SystemState, body: Mapping[str, object]) -> dict[str, object]:
    """Create the item `body` gives, with a new item_id: kept as an item POS 1 was sent; the item as POS 1 answers it."""
    values = item_values(body, new=True)
    with state.lock:
        items = current_items(state)
        _refuse_a_taken_sku(items, values["sku"], item_id=None)
        item: Entry = {"item_id": str(FIRST_ITEM_ID + len(items)), "description": "", "unit": "", **values}
        _send(state, ITEMS_SENT, item)
    return as_served(item)


def change_item(state: SystemState, item_id: str, body: Mapping[str, object]) -> dict[str, object]:
    """Change the fields `body` gives of the item `item_id`, kept as an item sent, and its rate as a price.

    An unknown item is refused (404, code 1002).
    """
    changes = item_values(body, new=False)
    with state.lock:
        items = current_items(state)
        if item_id not in items:
            raise PosRefusal(404, NO_SUCH_ITEM, "Item does not exist.")
        item = {**items[item_id], **changes}
        _refuse_a_taken_sku(items, item["sku"], item_id=item_id)
        _send(state, ITEMS_SENT, item)
        if "rate" in changes:
            _send(state, PRICES_SENT, {"item_id": item_id, "sku": item["sku"], "rate": item["rate"]})
    return as_served(item)


def item_values(body: Mapping[str, object], *, new: bool) -> dict[str, str]:
    """The item fields `body` gives, each checked; a new item needs a name, a SKU and a rate.

    Refuses the first value POS 1 cannot use, naming it (400, code 1001); other keys are ignored.
    """
    values: dict[str, str] = {}
    for name in ITEM_FIELDS:
        if name in body:
            values[name] = _checked(name, body[name])
        elif new and name in NEW_ITEM_NEEDS:
            raise invalid(name)
    return values


def _checked(name: str, value: object) -> str:
    """The value of the item field `name`, as kept, or refused naming it."""
    if name == "rate":
        return _rate(value)
    try:
        return str(ITEMS_SENT.field(name).parse(value))
    except Refusal:
        raise invalid(name) from None


def _rate(value: object) -> str:
    """A rate as kept ("120.00"): plain digits of at most two places, not negative, below MAX_RATE; else refused.

    A number or text written as RATE holds it; anything else (an exponent, a sign but a minus, a
    space, other digits) is refused. Minus zero is kept as zero.
    """
    if isinstance(value, bool) or not isinstance(value, int | float | str) or not RATE.fullmatch(str(value)):
        raise invalid("rate")
    rate = Decimal(str(value))
    if not 0 <= rate < MAX_RATE:
        raise invalid("rate")
    return str(abs(rate).quantize(CENTS))  # abs: "-0" is kept as "0.00"


def current_items(state: SystemState) -> dict[str, Entry]:
    """The items POS 1 holds, by item_id: the latest of each sent to it, without its number."""
    return {
        str(sent["item_id"]): {name: value for name, value in sent.items() if name != "number"}
        for sent in state.received(ITEMS_SENT.name)
    }


def _refuse_a_taken_sku(items: Mapping[str, Entry], sku: object, *, item_id: str | None) -> None:
    """Refuse `sku` when an item other than `item_id` has it (400, code 1001)."""
    if any(item["sku"] == sku and other_id != item_id for other_id, item in items.items()):
        raise PosRefusal(400, INVALID_VALUE, "An item with this SKU already exists.")


def _send(state: SystemState, kind: EntryKind, values: Mapping[str, object]) -> None:
    """Keep `values` as the next entry of `kind` POS 1 was sent; refused in the POS's format when the kind is full."""
    try:
        state.receive(kind.name, {"number": len(state.received(kind.name)) + 1, **values})
    except Refusal as refusal:
        raise PosRefusal(400, INVALID_VALUE, str(refusal)) from None


def as_served(item: Entry) -> dict[str, object]:
    """An item as POS 1 answers it: its rate as a number."""
    return {**item, "rate": float(item["rate"])}
