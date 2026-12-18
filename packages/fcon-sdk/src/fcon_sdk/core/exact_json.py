"""JSON with exact decimals (owner, 18-Dec-2026, issue 37): a `Decimal` is written as the number it spells, never a float.

`json.dumps` refuses a `Decimal`, and `json.loads` reads `12.10` as a float, losing its places
and, for a number like `0.30000000000000004`, its value. `exact_json` writes a decimal as its own
text, so `12.10` stays `12.10`; `read_exact_json` reads every number with a point back as a
`Decimal`, and whole numbers as `int`. Used for a pushed event's record, from the file `fcon data
push` reads to the inbox's `jsonb` payload (which Postgres keeps as `numeric`) and back.
"""

import json
import math
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import cast


def exact_json(value: object) -> str:
    """The JSON text of `value`, decimals written exactly, keys in their own order, no spaces.

    Raises `ValueError` for a decimal or float that is not a finite number, and `TypeError` for a
    value with no JSON form, such as a set or a time.
    """
    match value:
        case None | bool() | int() | str():
            return json.dumps(value, ensure_ascii=False)
        case Decimal() | float() if not math.isfinite(value):
            raise ValueError(f"{value} is not a finite number")
        case Decimal():
            return str(value)
        case float():
            return repr(value)
        case Mapping():
            members = cast(Mapping[object, object], value).items()
            return "{" + ",".join(f"{exact_json(str(name))}:{exact_json(item)}" for name, item in members) + "}"
        case Sequence():
            return "[" + ",".join(exact_json(item) for item in cast(Sequence[object], value)) + "]"
        case _:
            raise TypeError(f"a {type(value).__name__} has no JSON form")


def read_exact_json(text: str) -> object:
    """The value JSON text spells, every number with a point or an exponent a `Decimal`, whole numbers `int`."""
    return json.loads(text, parse_float=Decimal)
