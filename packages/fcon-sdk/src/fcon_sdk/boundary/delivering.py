"""A block of changes as it crosses to a host for a deliver task, and its outcomes as they come back (engine-tasks, decision 7).

The changes are one Arrow IPC stream: each change's fields as columns, in the encoding of
`columns`, with the names of the fields it doesn't have (`records`; a delete has the key's last
stored content, or no record), beside the hub's columns: `_fcon_change_id`, `_fcon_op`,
`_fcon_key`, `_fcon_idem` (its idempotency key), `_fcon_known` (the destination's ids of the key's
pieces, JSON text) and `_fcon_maybe_sent`. The outcomes are an Arrow IPC stream of one row per
piece the host sent after the route's transforms (route-transforms decision 1): its `change_id`,
`status`, `dest_id` and `reason`, and the piece's `op`, `key` and `record` (JSON text), so the
ledger keeps the exact payload; then one row per source key that was sent nothing, every other
column null: named in `skipped_key` when the route's transforms skipped it, in `undeleted_key` when
the destination skips its delete (#146). Both are validated fully when read, as a crossing block is
(`blocks`); whether the outcomes answer the block is the supervisor's check.
"""

# pyarrow ships no type information, so pyright cannot follow its calls; the tests check every way in and out.
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, cast, get_args

import pyarrow as pa

from fcon_sdk.boundary.blocks import DECODED_CAP, arrow_stream, read_table, rows_of
from fcon_sdk.boundary.frames import ProtocolError
from fcon_sdk.boundary.records import ABSENT, record_columns, record_in
from fcon_sdk.changes import Change, Op, Outcome

CHANGE_ID = "_fcon_change_id"
OP = "_fcon_op"
KEY = "_fcon_key"
IDEM = "_fcon_idem"
KNOWN = "_fcon_known"
MAYBE_SENT = "_fcon_maybe_sent"
CHANGE_COLUMNS = {  # the hub's columns of a change, and their types
    CHANGE_ID: pa.string(),
    OP: pa.string(),
    KEY: pa.string(),
    IDEM: pa.string(),
    KNOWN: pa.string(),
    MAYBE_SENT: pa.bool_(),
    ABSENT: pa.string(),
}
_OPS = frozenset(get_args(Op.__value__))
_OUTCOME_COLUMNS = {
    "change_id": pa.string(),
    "status": pa.string(),
    "dest_id": pa.string(),
    "reason": pa.string(),
    "op": pa.string(),
    "key": pa.string(),
    "record": pa.string(),  # JSON text, null for none
    "skipped_key": pa.string(),  # a source key the transforms skipped, on a row of its own
    "undeleted_key": pa.string(),  # a source key whose delete the destination skips, on a row of its own
}
_PIECE_COLUMNS = ("change_id", "status", "dest_id", "reason", "op", "key", "record")


def encode_changes(changes: Sequence[Change]) -> bytes:
    """The changes as one Arrow IPC stream; nothing for no changes.

    Raises `ValueError` for a field named like the hub's columns (`_fcon_…`).
    """
    if not changes:
        return b""
    columns = change_columns(changes)
    return arrow_stream([field for field, _ in columns], [array for _, array in columns])


def change_columns(changes: Sequence[Change]) -> list[tuple[Any, Any]]:
    """The changes as columns, each an Arrow field beside its array: their records' fields, then the hub's.

    Raises as `record_columns`.
    """
    hub: dict[str, list[Any]] = {
        CHANGE_ID: [change.change_id for change in changes],
        OP: [change.op for change in changes],
        KEY: [change.key for change in changes],
        IDEM: [change.idem_key for change in changes],
        KNOWN: [json.dumps(dict(change.dest_ids), sort_keys=True) for change in changes],
        MAYBE_SENT: [change.maybe_sent for change in changes],
    }
    columns = record_columns([change.record for change in changes])
    return columns + [
        (pa.field(name, CHANGE_COLUMNS[name]), pa.array(values, CHANGE_COLUMNS[name])) for name, values in hub.items()
    ]


def _required(row: Mapping[str, Any], name: str) -> Any:
    """A hub column's value in the row; raises `ProtocolError` when it is null."""
    value = row[name]
    if value is None:
        raise ProtocolError(f"a change crossed without its {name}")
    return value


def _known(text: str) -> dict[str, str | None]:
    """The known pieces a change carries: ids by change id; raises `ProtocolError` for anything else."""
    try:
        known = json.loads(text)
    except ValueError, RecursionError:
        known = None
    if not isinstance(known, dict) or not all(
        isinstance(value, str | None) for value in cast(dict[str, object], known).values()
    ):
        raise ProtocolError("a change's known pieces are not ids by change")
    return cast(dict[str, str | None], known)


def change_in(row: Mapping[str, Any], fields: Mapping[str, Any]) -> Change:
    """The change a row holds, its record in the columns `fields`, checked; raises `ProtocolError` for one the hub never sends."""
    op = _required(row, OP)
    if op not in _OPS:
        raise ProtocolError(f"a change's operation is {op}")
    return Change(
        _required(row, CHANGE_ID),
        op,
        _required(row, KEY),
        record_in(row, fields),
        _required(row, IDEM),
        _known(_required(row, KNOWN)),
        _required(row, MAYBE_SENT),
    )


def decode_changes(data: bytes, cap: int = DECODED_CAP) -> list[Change]:
    """The changes of a crossing block, as they went in; none for an empty body.

    Raises `ProtocolError` for a body that is not Arrow IPC, lacks a hub column, has a type no
    host writes, holds more than `cap` bytes once read, or a change the hub never sends.
    """
    if not data:
        return []
    table = read_table(data, cap, CHANGE_COLUMNS)
    fields = {field.name: field for field in table.schema if field.name not in CHANGE_COLUMNS}
    return [change_in(row, fields) for row in rows_of(table)]


@dataclass(frozen=True)
class SentPiece:
    """A piece a route sent its destination, as the ledger keeps it: its change id, op, key and record."""

    change_id: str
    op: Op
    key: str
    record: Mapping[str, object] | None


def _record_text(record: Mapping[str, object] | None) -> str | None:
    """A piece's record as JSON text, a value JSON has no type for as its text; None for none."""
    return None if record is None else json.dumps(record, default=str, sort_keys=True)


def as_kept(piece: Change) -> SentPiece:
    """The piece as the ledger keeps it: as it comes back beside its outcome, its record read back from JSON text."""
    return SentPiece(piece.change_id, piece.op, piece.key, _piece_record(_record_text(piece.record)))


@dataclass(frozen=True)
class CrossingOutcome:
    """A destination's answer for one piece as it crosses, with the piece sent: its op, key and record (masked)."""

    change_id: str
    status: str
    dest_id: str | None = None
    reason: str | None = None
    op: Op = "upsert"
    key: str = ""
    record: Mapping[str, object] | None = None


def encode_outcomes(
    pieces: Sequence[Change],
    outcomes: Mapping[str, Outcome],
    skipped: Sequence[str] = (),
    undeleted: Sequence[str] = (),
) -> bytes:
    """The pieces sent, each with its outcome from `outcomes` (by change id), then the source keys sent nothing, as one Arrow IPC stream.

    A record crosses as JSON text, a value JSON has no type for as its text.
    """
    rows: list[tuple[str | None, ...]] = [
        (
            piece.change_id,
            outcomes[piece.change_id].status,
            outcomes[piece.change_id].dest_id,
            outcomes[piece.change_id].reason,
            piece.op,
            piece.key,
            _record_text(piece.record),
            None,
            None,
        )
        for piece in pieces
    ]
    rows += [(None,) * len(_PIECE_COLUMNS) + (key, None) for key in skipped]
    rows += [(None,) * len(_PIECE_COLUMNS) + (None, key) for key in undeleted]
    fields = [pa.field(name, kind) for name, kind in _OUTCOME_COLUMNS.items()]
    arrays = [pa.array([row[at] for row in rows], kind) for at, kind in enumerate(_OUTCOME_COLUMNS.values())]
    return arrow_stream(fields, arrays)


def _piece_record(text: str | None) -> dict[str, object] | None:
    """A piece's record read back from its JSON text; raises `ProtocolError` for one that is not an object."""
    if text is None:
        return None
    try:
        record = json.loads(text)
    except ValueError, RecursionError:
        record = None
    if not isinstance(record, dict):
        raise ProtocolError("a piece's record is not an object")
    return cast(dict[str, object], record)


@dataclass(frozen=True)
class BlockAnswer:
    """A host's answer to a block: each piece sent with its outcome, and the source keys sent nothing, by why.

    The route's transforms `skipped` some; the destination skips the deletes of the `undeleted`.
    """

    outcomes: list[CrossingOutcome]
    skipped: list[str] = field(default_factory=list[str])
    undeleted: list[str] = field(default_factory=list[str])


@dataclass(frozen=True)
class UnsentKey:
    """A source key sent nothing: skipped by the route's transforms, or a delete its destination skips."""

    key: str
    is_skipped: bool


def unsent_key(row: Mapping[str, Any], skipped: str, undeleted: str) -> UnsentKey | None:
    """The source key a row says was sent nothing, in its column `skipped` or `undeleted`; None for a piece's row.

    Raises `ProtocolError` for a row that names one in both, or beside a piece.
    """
    named = [column for column in (skipped, undeleted) if row[column] is not None]
    if not named:
        return None
    if len(named) > 1:
        raise ProtocolError("a source key crossed as skipped and as not deleted")
    if any(value is not None for name, value in row.items() if name not in named):
        raise ProtocolError("a skipped key crossed with a piece")
    return UnsentKey(row[named[0]], is_skipped=named == [skipped])


def _outcome(row: Mapping[str, Any]) -> CrossingOutcome:
    """The outcome a row holds; raises `ProtocolError` for one without its piece or status, or a piece no host sends."""
    for name in ("change_id", "status", "op", "key"):
        if row[name] is None:
            raise ProtocolError(f"an outcome crossed without its {name}")
    if row["op"] not in _OPS:
        raise ProtocolError(f"a piece's operation is {row['op']}")
    record = _piece_record(row["record"])
    return CrossingOutcome(
        row["change_id"], row["status"], row["dest_id"], row["reason"], row["op"], row["key"], record
    )


def decode_outcomes(data: bytes, cap: int = DECODED_CAP) -> BlockAnswer:
    """The outcomes of a block with the pieces sent, and the source keys sent nothing, as the host sent them (a stream even for none).

    Raises `ProtocolError` for a body that is not Arrow IPC, has a column other than the
    outcomes', lacks one, holds more than `cap` bytes once read, an outcome without its piece
    or status, a piece no host sends, or a source key said skipped on a row with anything else.
    """
    table = read_table(data, cap, _OUTCOME_COLUMNS)
    if other := [name for name in table.schema.names if name not in _OUTCOME_COLUMNS]:
        raise ProtocolError(f"the outcomes' column {other[0]} is not one a host writes")
    answer = BlockAnswer([])
    for row in rows_of(table):
        unsent = unsent_key(row, "skipped_key", "undeleted_key")
        if unsent is None:
            answer.outcomes.append(_outcome(row))
        elif unsent.is_skipped:
            answer.skipped.append(unsent.key)
        else:
            answer.undeleted.append(unsent.key)
    return answer
