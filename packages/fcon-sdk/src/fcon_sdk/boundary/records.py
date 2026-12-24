"""Records as they cross with the fields each one has: a field it lacks stays absent, never holds nothing (approval-gate, decision 1).

A stream gives every record every column, so a destination would read a field a piece doesn't have
as one to empty, and overwrite the value it stores. So each record's row also names the fields it
lacks, in the hub's column `_fcon_absent`: a JSON list of names, or null when there is no record at
all. Used for what crosses for a delivery (`delivering`, `judging`); a read's blocks don't have it.
What comes back is checked as untrusted: the other side may run a package's code.
"""

# pyarrow ships no type information, so pyright cannot follow its calls; the tests check every way in and out.
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false

import json
from collections.abc import Mapping, Sequence
from typing import Any, cast

import pyarrow as pa

from fcon_sdk.boundary.blocks import value_in
from fcon_sdk.boundary.columns import column, refuse_hub_names
from fcon_sdk.boundary.frames import ProtocolError
from fcon_sdk.changes import Record

ABSENT = "_fcon_absent"


def record_columns(records: Sequence[Record | None]) -> list[tuple[Any, Any]]:
    """The records' fields as columns, each an Arrow field beside its array, then the fields each record lacks.

    Raises `ValueError` for a field named like the hub's columns (`_fcon_…`), and `TypeError` for
    a value with no encoding (`columns.column`).
    """
    names = list(dict.fromkeys(name for record in records if record is not None for name in record))
    refuse_hub_names(names)
    columns = [column(name, [None if record is None else record.get(name) for record in records]) for name in names]
    absent = [
        None if record is None else json.dumps([name for name in names if name not in record]) for record in records
    ]
    return [*columns, (pa.field(ABSENT, pa.string()), pa.array(absent, pa.string()))]


def names_in(text: str, what: str) -> frozenset[str]:
    """The names a hub column lists as JSON text; raises `ProtocolError`, naming `what`, for anything but a list of names."""
    try:
        names = json.loads(text)
    except ValueError, RecursionError:
        names = None
    if not isinstance(names, list) or not all(isinstance(name, str) for name in cast(list[object], names)):
        raise ProtocolError(f"{what} are not a list of names")
    return frozenset(cast(list[str], names))


def record_in(row: Mapping[str, Any], fields: Mapping[str, Any]) -> dict[str, object] | None:
    """The record a row holds in the columns `fields`, with only the fields it has; None when it holds none.

    Every value keeps its type, a float too: a piece judged first is written as it would have been.
    Raises `ProtocolError` for absent fields that don't fit the row: not a list of names, one the
    block has no column of, or one that holds a value.
    """
    absent = frozenset(fields) if row[ABSENT] is None else names_in(row[ABSENT], "a record's absent fields")
    if not absent <= fields.keys():
        raise ProtocolError("a record's absent field is not one of the block's")
    if any(row[name] is not None for name in absent):
        raise ProtocolError("a record has a value in a field it does not have")
    if row[ABSENT] is None:
        return None
    return {name: value_in(field, row[name], float) for name, field in fields.items() if name not in absent}
