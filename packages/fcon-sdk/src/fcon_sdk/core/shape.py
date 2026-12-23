"""The shape check: whether each record has the fields a dataset declares, of their types (R4.5; #49 point 5).

A dataset declares its shape as fields and Python types (`{"order_id": int, "note": str | None}`);
`read_shape` turns it into plain data, which the catalog spells as JSON. A field `| None` may be
missing or null; any other must be there and of its type; fields the shape does not name pass.
`check_records` says which records go on and which are set aside with their reasons, or, when
the flow asks for it, why the whole read fails. It runs twice, in the host and again in the
supervisor (#49 round 4), so it is one pure function both call.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from types import NoneType, UnionType
from typing import Literal, Union, cast, get_args, get_origin

type FieldKind = Literal["text", "integer", "number", "decimal", "boolean", "date", "time", "object", "list"]
type Record = Mapping[str, object]

_KINDS: dict[type, FieldKind] = {
    str: "text",
    int: "integer",
    float: "number",
    Decimal: "decimal",
    bool: "boolean",
    date: "date",
    datetime: "time",
    dict: "object",
    list: "list",
}
_SAID: dict[FieldKind, str] = {
    "text": "a text",
    "integer": "a whole number",
    "number": "a number",
    "decimal": "a decimal",
    "boolean": "true or false",
    "date": "a date",
    "time": "a time",
    "object": "an object",
    "list": "a list",
}


@dataclass(frozen=True)
class ShapeField:
    """One declared field: its name, its kind, and whether it may be missing or null."""

    name: str
    kind: FieldKind
    optional: bool = False


type Shape = tuple[ShapeField, ...]


def read_shape(declared: Mapping[str, object]) -> Shape:
    """The shape a dataset declares, from field names and Python types, in their order.

    Raises `ValueError`, naming the field, for a type a shape cannot check.
    """
    shape: list[ShapeField] = []
    for name, annotation in declared.items():
        optional = get_origin(annotation) in (Union, UnionType) and NoneType in get_args(annotation)
        plain = [each for each in get_args(annotation) if each is not NoneType] if optional else [annotation]
        kind = _KINDS.get(cast(type, plain[0])) if len(plain) == 1 else None
        if kind is None:
            raise ValueError(f"{name} is declared as {annotation}, which a shape cannot check")
        shape.append(ShapeField(name, kind, optional))
    return tuple(shape)


def shape_json(shape: Shape) -> dict[str, dict[str, object]]:
    """The shape as the catalog spells it: each field's kind, and `optional` when it may be missing."""
    return {each.name: {"kind": each.kind, "optional": each.optional} for each in shape}


def said_kind(kind: FieldKind) -> str:
    """A declared kind as a phrase: "a text", "a whole number"."""
    return _SAID[kind]


def _value_kind(value: object) -> str:
    """What a value is, as a phrase for a reason: "a text", "a whole number"."""
    for python, kind in reversed(_KINDS.items()):  # datetime before date, bool before int
        if isinstance(value, python):
            return _SAID[kind]
    return f"a {type(value).__name__}"


def _is_of(kind: FieldKind, value: object) -> bool:
    """Whether a value that is not None is of a declared kind."""
    match kind:
        case "integer":
            return isinstance(value, int) and not isinstance(value, bool)
        case "number":
            return isinstance(value, int | float) and not isinstance(value, bool)
        case "date":
            return isinstance(value, date) and not isinstance(value, datetime)
        case "object":
            return isinstance(value, Mapping)
        case "list":
            return isinstance(value, list | tuple)
        case _:
            python = next(python for python, each in _KINDS.items() if each == kind)
            return isinstance(value, python)


def invalid_reasons(shape: Shape, record: Record) -> list[str]:
    """Why the record does not fit the shape, one reason per field, in the shape's order; none when it fits."""
    reasons: list[str] = []
    for each in shape:
        value = record.get(each.name)
        if value is None:
            if not each.optional:
                reasons.append(f"{each.name} is {'null' if each.name in record else 'missing'}")
        elif not _is_of(each.kind, value):
            reasons.append(f"{each.name} is {_value_kind(value)}, not {_SAID[each.kind]}")
    return reasons


@dataclass(frozen=True)
class ShapeVerdict:
    """What the shape check decided for a read: records that go on, those set aside by key with their reasons.

    `failure` says why the whole read fails, when the flow asked for that and a record is invalid.
    """

    passing: tuple[Record, ...]
    set_aside: tuple[tuple[str, tuple[str, ...]], ...]
    failure: str | None = None


def check_records(shape: Shape, records: Iterable[Record], key_field: str, *, fail_read: bool) -> ShapeVerdict:
    """Checks each record against the shape; with `fail_read`, the first invalid one fails the read."""
    passing: list[Record] = []
    set_aside: list[tuple[str, tuple[str, ...]]] = []
    for record in records:
        reasons = invalid_reasons(shape, record)
        if not reasons:
            passing.append(record)
            continue
        key = str(record.get(key_field, "(no key)"))
        if fail_read:
            return ShapeVerdict((), (), f"record {key}: {'; '.join(reasons)}")
        set_aside.append((key, tuple(reasons)))
    return ShapeVerdict(tuple(passing), tuple(set_aside))


def fingerprinted_fields(shape: Shape | None, exclude: Sequence[str] = ()) -> tuple[str, ...] | None:
    """The fields a record's fingerprint covers: the shape's, less `exclude`; None (the whole record) without a shape."""
    if shape is None:
        return None
    return tuple(each.name for each in shape if each.name not in exclude)
