"""How a record's fields become Arrow columns and come back: one encoding for stored and crossing blocks (host-boundary decision 4).

A field whose values all share one simple type (bool, whole number within 64 bits, float, text,
decimal of one number of places, time, date) is a typed column. Any other, such as nested values or a field of
mixed types, is JSON text in canonical form (`canonical_json`), its field metadata saying
`fcon.json = 1`, and is read back as it went in: `12.00` stays `12.00`. Moved here from the
server's block format (ADR 0021), which imports it unchanged.
"""

# pyarrow ships no type information, so pyright cannot follow its calls; the tests check every way in and out.
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false

import json
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pyarrow as pa

from fcon_sdk.core.fingerprints import canonical_json

HUB_PREFIX = "_fcon_"  # the hub's own columns; a record's field may not start with it
JSON_TEXT = {b"fcon.json": b"1"}  # field metadata: the column holds each value as JSON text
_SIMPLE = (bool, int, float, str, datetime, date)
_PLAIN = frozenset({bool, int, float, str, date})  # simple types with nothing more to compare
_INT64 = range(-(2**63), 2**63)  # whole numbers an Arrow column holds; one past them is JSON text
_DECIMAL_DIGITS = 76  # the most digits an Arrow decimal column holds; one past them is JSON text


def _type_of(value: object) -> object:
    """What decides whether two values share a typed column: their type, and a decimal's places."""
    if isinstance(value, Decimal):
        return (Decimal, value.as_tuple().exponent) if _digits(value) <= _DECIMAL_DIGITS else None
    if isinstance(value, datetime):
        return (datetime, value.tzinfo is None)
    if type(value) is int and value not in _INT64:
        return None
    return type(value) if isinstance(value, _SIMPLE) else None


def _digits(value: Decimal) -> int:
    """How many digits a decimal column needs for the value: its digits, with the zeros its exponent adds."""
    sign_digits_exponent = value.as_tuple()
    exponent = sign_digits_exponent.exponent
    exponent = exponent if isinstance(exponent, int) else 0  # not a number or infinite: Arrow refuses it as before
    digits = len(sign_digits_exponent.digits)
    return digits + exponent if exponent >= 0 else max(digits, -exponent)


def _is_typed(values: list[Any]) -> bool:
    """Whether the values share one simple type, so they make a typed column.

    Most columns hold one plain type, seen from the values' types alone; decimals' places,
    times' offsets and whole numbers' size are compared only when there is more to see.
    """
    kinds = {type(value) for value in values if value is not None}
    if len(kinds) == 1 and kinds <= _PLAIN and kinds != {int}:
        return True
    types = {_type_of(value) for value in values if value is not None}
    return len(types) <= 1 and None not in types


def refuse_hub_names(names: list[str]) -> None:
    """Raises `ValueError` for a record field named like the hub's own columns (`_fcon_…`)."""
    if reserved := [name for name in names if name.startswith(HUB_PREFIX)]:
        raise ValueError(f"a record's field may not start with {HUB_PREFIX}: {', '.join(reserved)}")


def column(name: str, values: list[Any]) -> tuple[Any, Any]:
    """One field's Arrow field and array: typed when its values share one simple type, else JSON text marked so."""
    if all(value is None for value in values):  # typed as text, never as Arrow's null type, which a reader refuses
        return pa.field(name, pa.string()), pa.array(values, pa.string())
    if _is_typed(values):
        array = pa.array(values)
        return pa.field(name, array.type), array
    texts = [None if value is None else canonical_json(value) for value in values]
    return pa.field(name, pa.string(), metadata=JSON_TEXT), pa.array(texts, pa.string())


_UNTAG: dict[str, Any] = {"$decimal": Decimal, "$time": datetime.fromisoformat, "$date": date.fromisoformat}


def _untagged(members: dict[str, Any]) -> Any:
    """A JSON object read back: a decimal, time or date its tag names (`canonical_json`), else the object."""
    if len(members) == 1:
        ((tag, text),) = members.items()
        if tag in _UNTAG:
            return _UNTAG[tag](text)
    return members


def value_of(field: Any, value: Any, number: Callable[[str], object] = Decimal) -> Any:
    """A column's value as it went in: JSON text read back, decimals as decimals.

    A float in JSON text comes back as `number` reads it: a decimal, as stored and read records
    have it, unless what crosses must keep its type (`float`).
    """
    if value is not None and field.metadata == JSON_TEXT:
        return json.loads(value, parse_float=number, object_hook=_untagged)
    return value
