"""What crosses for the approval gate: a block shaped but not written, and what the destination has now (approval-gate, decisions 1 and 6).

The supervisor asks with a `shape` frame, whose body is a block of source changes as a `deliver`
frame's is, and the host answers `shaped`: an Arrow IPC stream of the pieces the route's transforms
made, encoded as changes are (`delivering`) beside the names of the route's preconditions that say
a person must approve each (`_fcon_preconditions`, a JSON list), then one row per source key that was sent nothing,
named in `_fcon_skipped_key` when the transforms skipped it or in `_fcon_undeleted_key` when the
destination skips its delete, every other column null. A `current` frame's answer has one row per
change the destination could say something of: its change id beside the destination's record, or no
record when it lacks one.

Nothing here is masked: the pieces are what will be written, and a current value is compared with
them. Whoever reads an answer masks what it logs or keeps. Both are validated fully when read;
whether they answer the block asked about is the supervisor's check.
"""

# pyarrow ships no type information, so pyright cannot follow its calls; the tests check every way in and out.
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false

import json
from collections.abc import Mapping
from dataclasses import dataclass, field

import pyarrow as pa

from fcon_sdk.boundary.blocks import DECODED_CAP, arrow_stream, read_table, rows_of
from fcon_sdk.boundary.delivering import CHANGE_COLUMNS, CHANGE_ID, change_columns, change_in, unsent_key
from fcon_sdk.boundary.frames import ProtocolError
from fcon_sdk.boundary.records import ABSENT, names_in, record_columns, record_in
from fcon_sdk.changes import Change, Record

SKIPPED_KEY = "_fcon_skipped_key"
UNDELETED_KEY = "_fcon_undeleted_key"
PRECONDITIONS = "_fcon_preconditions"
_SHAPED_COLUMNS = {
    **CHANGE_COLUMNS,
    PRECONDITIONS: pa.string(),
    SKIPPED_KEY: pa.string(),
    UNDELETED_KEY: pa.string(),
}
_CURRENT_COLUMNS = {CHANGE_ID: pa.string(), ABSENT: pa.string()}


@dataclass(frozen=True)
class ShapedBlock:
    """What a route makes of a block's source changes: the pieces as they would be written, and the source keys sent nothing.

    The route's transforms `skipped` some keys; the destination skips the deletes of the
    `undeleted`. `preconditions` names, by change id, the route's own that say a person must approve
    a piece; a piece none of them holds is left out of it. The pieces may hold the task's secrets,
    so they are left out when it is printed.
    """

    pieces: tuple[Change, ...] = field(repr=False)
    skipped: tuple[str, ...] = ()
    undeleted: tuple[str, ...] = ()
    preconditions: Mapping[str, frozenset[str]] = field(default_factory=dict[str, frozenset[str]])


def encode_shaped(shaped: ShapedBlock) -> bytes:
    """The shaped block as one Arrow IPC stream.

    Raises `ValueError` for a field named like the hub's columns, and `TypeError` for a value with
    no encoding.
    """
    skipped, undeleted = list(shaped.skipped), list(shaped.undeleted)
    unsent = {
        SKIPPED_KEY: pa.array(skipped + [None] * len(undeleted), pa.string()),
        UNDELETED_KEY: pa.array([None] * len(skipped) + undeleted, pa.string()),
    }
    held = [json.dumps(sorted(shaped.preconditions.get(piece.change_id, ()))) for piece in shaped.pieces]
    columns = [
        *change_columns(shaped.pieces),
        (pa.field(PRECONDITIONS, pa.string()), pa.array(held, pa.string())),
    ]
    pieces = pa.Table.from_arrays([array for _, array in columns], schema=pa.schema([field for field, _ in columns]))
    # Each table lacks the other's columns, which are null in its rows.
    whole = pa.concat_tables([pieces, pa.table(unsent)], promote_options="default")
    return arrow_stream(list(whole.schema), whole.columns)


def decode_shaped(data: bytes, cap: int = DECODED_CAP) -> ShapedBlock:
    """The shaped block a host sent.

    Raises `ProtocolError` for a body that is not Arrow IPC, lacks a hub column, has a type no
    host writes, holds more than `cap` bytes once read, a piece no host sends, or a source key
    said to be sent nothing on a row with anything else.
    """
    table = read_table(data, cap, _SHAPED_COLUMNS)
    fields = {field.name: field for field in table.schema if field.name not in _SHAPED_COLUMNS}
    pieces: list[Change] = []
    skipped: list[str] = []
    undeleted: list[str] = []
    preconditions: dict[str, frozenset[str]] = {}
    for row in rows_of(table):
        unsent = unsent_key(row, SKIPPED_KEY, UNDELETED_KEY)
        if unsent is None:
            pieces.append(change_in(row, fields))
            if held_by := _preconditions(row[PRECONDITIONS]):
                preconditions[pieces[-1].change_id] = held_by
        else:
            (skipped if unsent.is_skipped else undeleted).append(unsent.key)
    return ShapedBlock(tuple(pieces), tuple(skipped), tuple(undeleted), preconditions)


def _preconditions(text: str | None) -> frozenset[str]:
    """The preconditions that hold a piece, from its row; raises `ProtocolError` for a row that lists none, not even an empty list."""
    if text is None:
        raise ProtocolError(f"a piece crossed without its {PRECONDITIONS}")
    return names_in(text, "a piece's preconditions")


def encode_current(records: Mapping[str, Record | None]) -> bytes:
    """What the destination has now, by change id (None for a record it lacks), as one Arrow IPC stream.

    Raises as `encode_shaped`.
    """
    columns = [
        *record_columns(list(records.values())),
        (pa.field(CHANGE_ID, pa.string()), pa.array(records, pa.string())),
    ]
    return arrow_stream([field for field, _ in columns], [array for _, array in columns])


def decode_current(data: bytes, cap: int = DECODED_CAP) -> list[tuple[str, Record | None]]:
    """Each change id a host answered for, in its order, with the destination's record or None for one it lacks.

    Raises `ProtocolError` as `decode_shaped`, and for a row without its change id.
    """
    table = read_table(data, cap, _CURRENT_COLUMNS)
    fields = {field.name: field for field in table.schema if field.name not in _CURRENT_COLUMNS}
    answered: list[tuple[str, Record | None]] = []
    for row in rows_of(table):
        if row[CHANGE_ID] is None:
            raise ProtocolError(f"a current record crossed without its {CHANGE_ID}")
        answered.append((row[CHANGE_ID], record_in(row, fields)))
    return answered
