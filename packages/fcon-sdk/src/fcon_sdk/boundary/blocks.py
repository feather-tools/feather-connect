"""A block of records as it crosses from host to supervisor: an Arrow IPC stream (host-boundary decision 4; #49 rounds 2, 5 and 6).

Each row is a record after the dataset transforms, in the columns `columns` makes, plus two hub
columns: `_fcon_source_key`, the key the record was read with, so the supervisor can refuse a
transform that changed it; and `_fcon_invalid`, the host's shape-check reasons, or null, so an
invalid record is set aside rather than lost. The cursor, deletes and last mark travel in the
frame's header, and so does the time the source closed through, when it says one (`closing`). Decoding validates the stream fully, since the host runs untrusted code.
"""

# pyarrow ships no type information, so pyright cannot follow its calls; the tests check every way in and out.
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

import pyarrow as pa

from fcon_sdk.boundary.columns import HUB_PREFIX, column, refuse_hub_names, value_of
from fcon_sdk.boundary.frames import BLOCK_CAP, ProtocolError

SOURCE_KEY = "_fcon_source_key"
INVALID = "_fcon_invalid"
_HUB = {SOURCE_KEY: pa.string(), INVALID: pa.string()}  # the hub's columns of a crossing block, and their types
DECODED_CAP = 4 * BLOCK_CAP  # bytes a block may hold once read: room for typed columns, not for a compression bomb
_SENT_TYPES = (  # what `columns.column` writes; a block with any other type was not written by a host
    pa.types.is_boolean,
    pa.types.is_integer,
    pa.types.is_floating,
    pa.types.is_string,
    pa.types.is_decimal,
    pa.types.is_timestamp,
    pa.types.is_date,
)


def closing(closed_through: datetime | None) -> dict[str, object]:
    """A block frame's `closed_through` field, ISO 8601, when its source closed a period; none when it did not."""
    return {} if closed_through is None else {"closed_through": closed_through.isoformat()}


def latest(known: datetime | None, said: datetime | None) -> datetime | None:
    """The later of two closed-through times, either of which may be None: a period once closed stays closed."""
    return said if known is None or (said is not None and said > known) else known


@dataclass(frozen=True)
class CrossingRecord:
    """One record crossing: the key it was read with, the record after the transforms, why it fails the shape (or None)."""

    source_key: str
    record: Mapping[str, object]
    invalid: str | None = None


def encode_block(records: Sequence[CrossingRecord]) -> bytes:
    """The records as one Arrow IPC stream; nothing for no records.

    Raises `ValueError` for a field named like the hub's columns (`_fcon_…`).
    """
    if not records:
        return b""
    names = list(dict.fromkeys(name for each in records for name in each.record))
    refuse_hub_names(names)
    columns = [column(name, [each.record.get(name) for each in records]) for name in names]
    fields = [field for field, _ in columns] + [pa.field(SOURCE_KEY, pa.string()), pa.field(INVALID, pa.string())]
    arrays = [array for _, array in columns] + [
        pa.array([each.source_key for each in records], pa.string()),
        pa.array([each.invalid for each in records], pa.string()),
    ]
    return arrow_stream(fields, arrays)


def arrow_stream(fields: Sequence[Any], arrays: Sequence[Any]) -> bytes:
    """The columns as one Arrow IPC stream: each field beside its array."""
    table = pa.Table.from_arrays(list(arrays), schema=pa.schema(fields))
    sink = pa.BufferOutputStream()
    with pa.ipc.new_stream(sink, table.schema) as writer:
        writer.write_table(table)
    return sink.getvalue().to_pybytes()


_WORDS = {"string": "texts", "bool": "true or false"}  # how a hub column's type is named in an error


def _refuse_unsent_columns(schema: Any, hub: Mapping[str, Any]) -> None:
    """Raises `ProtocolError` for a column no host writes: one named like the hub's own, or of a type such as null."""
    for field in schema:
        if field.name.startswith(HUB_PREFIX) and field.name not in hub:
            raise ProtocolError(f"the block's column {field.name} is the hub's own")
        if not any(is_type(field.type) for is_type in _SENT_TYPES):
            raise ProtocolError(f"the block's column {field.name} is {field.type}, a type the hub never sends")


def read_table(data: bytes, cap: int, hub: Mapping[str, Any]) -> Any:
    """A crossing stream's table, read batch by batch up to `cap` bytes and fully validated.

    `hub` names the columns it must have once each, with their Arrow types. Raises
    `ProtocolError` for a stream that is not Arrow IPC, has a type no host writes or a column
    named like the hub's but not in `hub`, lacks one of `hub`'s, or holds more than `cap` bytes
    once read.
    """
    try:
        reader = pa.ipc.open_stream(pa.py_buffer(data))
        _refuse_unsent_columns(reader.schema, hub)
        batches: list[Any] = []
        for batch in reader:
            batches.append(batch)
            if sum(each.nbytes for each in batches) > cap:
                raise ProtocolError(f"the block holds more than {cap} bytes once read")
        table = pa.Table.from_batches(batches, reader.schema)
        table.validate(full=True)
    except pa.ArrowException as err:
        raise ProtocolError("the block is not Arrow IPC") from err
    for name, kind in hub.items():
        if table.schema.names.count(name) != 1 or table.schema.field(name).type != kind:
            raise ProtocolError(f"the block has no {name} column of {_WORDS[str(kind)]}")
    return table


def value_in(field: Any, value: Any, number: Callable[[str], object] = Decimal) -> Any:
    """A column's value as it went in (`columns.value_of`); raises `ProtocolError` for JSON text that does not read back."""
    try:
        return value_of(field, value, number)
    except (ValueError, TypeError, ArithmeticError, RecursionError) as err:
        raise ProtocolError(f"the block's column {field.name} does not read back") from err


def rows_of(table: Any) -> list[dict[str, Any]]:
    """The table's rows; raises `ProtocolError` for values Python cannot hold, such as a date past the year 9999."""
    try:
        return table.to_pylist()
    except (pa.ArrowException, ArithmeticError, ValueError) as err:
        raise ProtocolError("the block's values do not read back") from err


def _source_key(row: Mapping[str, Any]) -> str:
    """A row's source key; raises `ProtocolError` for a row without one."""
    key = row[SOURCE_KEY]
    if key is None:
        raise ProtocolError("a record crossed without its source key")
    return key


def decode_block(data: bytes, cap: int = DECODED_CAP) -> list[CrossingRecord]:
    """The records of a crossing block, as they went in; none for an empty body.

    Raises `ProtocolError` for a body that is not Arrow IPC, lacks the hub's columns, has a type
    no host writes, holds more than `cap` bytes once read, or has JSON text that does not read back.
    """
    if not data:
        return []
    table = read_table(data, cap, _HUB)
    fields = {field.name: field for field in table.schema if field.name not in _HUB}
    return [
        CrossingRecord(
            source_key=_source_key(row),
            record={name: value_in(field, row[name]) for name, field in fields.items()},
            invalid=row[INVALID],
        )
        for row in rows_of(table)
    ]
