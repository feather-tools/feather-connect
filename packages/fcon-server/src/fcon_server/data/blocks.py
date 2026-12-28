"""Record blocks: a version's records, or a complete read's key list, as one zstd Parquet file.

Stored-versions design decision 4 and ADR 0023. Reading and sealing write a block's bytes to
`fcon.record_block.data`; the snapshot reads them back. Only pyarrow reads or writes them.

- A records block has the records' fields as typed columns, plus the hub's own columns, prefixed
  `_fcon_`: `_fcon_deleted` (the record was deleted at the source), `_fcon_moved_from` (the
  partition id the record left, or null) and `_fcon_fingerprint` (the 32-byte fingerprint the
  record was read with, so sealing need not compute it again; null for a delete record). The
  fields are encoded by the flow library's `fcon_sdk.boundary.columns`, which crossing blocks
  share: a field whose values are not all of one simple type is JSON text marked `fcon.json = 1`,
  read back as it went in, so `12.00` stays `12.00`.
- A key-list block has two columns: `key` and the 32-byte `fingerprint`.
- Every block's key-value metadata says `fcon.format = 1`; a reader refuses another or none.
- Reserved for erasure, not used yet: a personal field encrypted with a person's key will be a
  binary column whose field metadata says `fcon.encrypted = person-key`, beside a
  `_fcon_person` column holding the person's id. Nothing encrypts yet, so a reader refuses such
  a field rather than show its ciphertext.
"""

# pyarrow ships no type information, so pyright cannot follow its calls; the tests check every way in and out.
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false

import io
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import pyarrow as pa
import pyarrow.parquet as pq

from fcon_sdk.boundary.columns import column, refuse_hub_names, value_of

FORMAT_KEY = b"fcon.format"
FORMAT = b"1"
DELETED = "_fcon_deleted"
MOVED_FROM = "_fcon_moved_from"
FINGERPRINT = "_fcon_fingerprint"
_HUB_COLUMNS = (DELETED, MOVED_FROM, FINGERPRINT)
ENCRYPTED = b"fcon.encrypted"  # field metadata, reserved for erasure (ADR 0023)
PERSON_KEY = b"person-key"  # ENCRYPTED's value: encrypted with the person's own key
PERSON = "_fcon_person"  # reserved: the person whose key encrypts the row's personal fields
_COMPRESSION = "zstd"


class BlockFormatError(Exception):
    """A block this version cannot read: not Parquet, another format or none, or an encrypted field."""


@dataclass(frozen=True)
class BlockRecord:
    """One record in a block: its fields, whether it was deleted, the partition it moved from, its fingerprint."""

    fields: dict[str, Any]
    is_deleted: bool = False
    moved_from: UUID | None = None
    fingerprint: bytes | None = None


def write_columns(fields: list[Any], arrays: list[Any]) -> bytes:
    """One Parquet file of these columns, compressed with zstd, its metadata saying the format."""
    table = pa.Table.from_arrays(arrays, schema=pa.schema(fields, metadata={FORMAT_KEY: FORMAT}))
    sink = io.BytesIO()
    pq.write_table(table, sink, compression=_COMPRESSION)
    return sink.getvalue()


def encode_records(records: Sequence[BlockRecord]) -> bytes:
    """The records as one block; a field a record lacks is null in its row.

    Raises `ValueError` for a field named like the hub's own columns (`_fcon_…`).
    """
    names = list(dict.fromkeys(name for record in records for name in record.fields))
    refuse_hub_names(names)
    columns = [column(name, [record.fields.get(name) for record in records]) for name in names]
    hub = [pa.field(DELETED, pa.bool_()), pa.field(MOVED_FROM, pa.string()), pa.field(FINGERPRINT, pa.binary(32))]
    arrays = [array for _, array in columns] + [
        pa.array([record.is_deleted for record in records], pa.bool_()),
        pa.array([None if record.moved_from is None else str(record.moved_from) for record in records], pa.string()),
        pa.array([record.fingerprint for record in records], pa.binary(32)),
    ]
    fields = [field for field, _ in columns] + hub
    return write_columns(fields, arrays)


def read_columns(data: bytes, columns: list[str] | None = None) -> Any:
    """The block's table, or only `columns` of it, once its format is checked.

    A block of no records has no field's column: its empty table is given without `columns`.

    Raises `BlockFormatError` for a block it cannot read.
    """
    try:
        # One thread: a block is small, and pyarrow's thread pool can hang a process as it exits (Linux).
        if columns is not None and not pq.read_metadata(io.BytesIO(data)).num_rows:
            columns = None
        table = pq.read_table(io.BytesIO(data), columns=columns, use_threads=False)
    except pa.ArrowInvalid as err:
        raise BlockFormatError("the block is not a Parquet file") from err
    found = (table.schema.metadata or {}).get(FORMAT_KEY)
    if found is None:
        raise BlockFormatError("the block says no format; this version reads format 1")
    if found != FORMAT:
        raise BlockFormatError(f"the block is format {found.decode()}; this version reads format 1")
    return table


def decode_records(data: bytes) -> list[BlockRecord]:
    """The records of a block, as they went in.

    Raises `BlockFormatError` for a block it cannot read, and for a field encrypted per person,
    which this version cannot decrypt.
    """
    table = read_columns(data)
    fields = {field.name: field for field in table.schema if field.name not in _HUB_COLUMNS}
    for field in fields.values():
        if field.metadata and ENCRYPTED in field.metadata:
            raise BlockFormatError(f"the field {field.name} is encrypted per person; this version cannot read it")
    return [
        BlockRecord(
            fields={name: value_of(field, row[name]) for name, field in fields.items()},
            is_deleted=row[DELETED],
            moved_from=None if row[MOVED_FROM] is None else UUID(row[MOVED_FROM]),
            fingerprint=row[FINGERPRINT],
        )
        for row in table.to_pylist()
    ]


def with_moved_from(data: bytes, moved: Mapping[int, UUID]) -> bytes:
    """The records block with the partition each row of `moved` left set to its value; every other column as it was.

    The seal's word on where a record moved from, which may differ from what its read saw (ADR 0061).
    Raises `BlockFormatError` for a block it cannot read.
    """
    table = read_columns(data)
    index = table.schema.get_field_index(MOVED_FROM)
    values = table.column(MOVED_FROM).to_pylist()
    for row, partition_id in moved.items():
        values[row] = str(partition_id)
    table = table.set_column(index, table.schema.field(index), pa.array(values, pa.string()))
    sink = io.BytesIO()
    pq.write_table(table, sink, compression=_COMPRESSION)
    return sink.getvalue()


def decode_fingerprints(data: bytes, key_field: str) -> list[tuple[Any, bytes | None]]:
    """Each record's key field value and fingerprint, reading only those two columns of the block.

    Raises `BlockFormatError` for a block it cannot read.
    """
    table = read_columns(data, [key_field, FINGERPRINT])
    if not table.num_rows:
        return []
    key = table.schema.field(key_field)
    return [
        (value_of(key, value), fingerprint)
        for value, fingerprint in zip(
            table.column(key_field).to_pylist(), table.column(FINGERPRINT).to_pylist(), strict=True
        )
    ]


def decode_column(data: bytes, name: str) -> list[Any]:
    """The values of the column `name` of a block, as they went in, reading only that column.

    Raises `BlockFormatError` for a block it cannot read.
    """
    table = read_columns(data, [name])
    if not table.num_rows:
        return []
    field = table.schema.field(name)
    return [value_of(field, value) for value in table.column(name).to_pylist()]


def encode_keys(keys: Sequence[tuple[str, bytes]]) -> bytes:
    """A complete read's key list as one block: each key with its 32-byte fingerprint."""
    fields = [pa.field("key", pa.string()), pa.field("fingerprint", pa.binary(32))]
    arrays = [
        pa.array([key for key, _ in keys], pa.string()),
        pa.array([fingerprint for _, fingerprint in keys], pa.binary(32)),
    ]
    return write_columns(fields, arrays)


def decode_keys(data: bytes) -> list[tuple[str, bytes]]:
    """The keys and fingerprints of a key-list block; raises `BlockFormatError` for one it cannot read."""
    return [(row["key"], row["fingerprint"]) for row in read_columns(data).to_pylist()]
