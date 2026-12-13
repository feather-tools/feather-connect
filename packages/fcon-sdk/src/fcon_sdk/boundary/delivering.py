"""A block of changes as it crosses to a host for a deliver task, and its outcomes as they come back (engine-tasks, decision 7).

The changes are one Arrow IPC stream: each change's fields as columns, in the encoding of
`columns` (a delete has the key's last stored content, or none), beside the hub's columns:
`_fcon_change_id`, `_fcon_op`, `_fcon_key`, `_fcon_idem` (its idempotency key), `_fcon_known`
(the destination's ids of the key's pieces, JSON text) and `_fcon_maybe_sent`. The outcomes are
an Arrow IPC stream of one row per piece the host sent after the route's transforms
(route-transforms decision 1): its `change_id`, `status`, `dest_id` and `reason`, and the
piece's `op`, `key` and `record` (JSON text), so the ledger keeps the exact payload; then one
row per source key the route's transforms skipped (no piece), naming it in `skipped_key`, every
other column null. Both are validated fully when read, as a crossing block is (`blocks`);
whether the outcomes answer the block is the supervisor's check.
"""

# pyarrow ships no type information, so pyright cannot follow its calls; the tests check every way in and out.
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast, get_args

import pyarrow as pa

from fcon_sdk.boundary.blocks import DECODED_CAP, arrow_stream, read_table, rows_of, value_in
from fcon_sdk.boundary.columns import column, refuse_hub_names
from fcon_sdk.boundary.frames import ProtocolError
from fcon_sdk.changes import Change, Op, Outcome

CHANGE_ID = "_fcon_change_id"
OP = "_fcon_op"
KEY = "_fcon_key"
IDEM = "_fcon_idem"
KNOWN = "_fcon_known"
MAYBE_SENT = "_fcon_maybe_sent"
_HUB = {
    CHANGE_ID: pa.string(),
    OP: pa.string(),
    KEY: pa.string(),
    IDEM: pa.string(),
    KNOWN: pa.string(),
    MAYBE_SENT: pa.bool_(),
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
}
_PIECE_COLUMNS = ("change_id", "status", "dest_id", "reason", "op", "key", "record")


def encode_changes(changes: Sequence[Change]) -> bytes:
    """The changes as one Arrow IPC stream; nothing for no changes.

    Raises `ValueError` for a field named like the hub's columns (`_fcon_…`).
    """
    if not changes:
        return b""
    records = [change.record or {} for change in changes]
    names = list(dict.fromkeys(name for record in records for name in record))
    refuse_hub_names(names)
    columns = [column(name, [record.get(name) for record in records]) for name in names]
    hub = {
        CHANGE_ID: [change.change_id for change in changes],
        OP: [change.op for change in changes],
        KEY: [change.key for change in changes],
        IDEM: [change.idem_key for change in changes],
        KNOWN: [json.dumps(dict(change.dest_ids), sort_keys=True) for change in changes],
        MAYBE_SENT: [change.maybe_sent for change in changes],
    }
    fields = [field for field, _ in columns] + [pa.field(name, kind) for name, kind in _HUB.items()]
    arrays = [array for _, array in columns] + [pa.array(hub[name], kind) for name, kind in _HUB.items()]
    return arrow_stream(fields, arrays)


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


def _change(row: Mapping[str, Any], fields: Mapping[str, Any]) -> Change:
    """The change a row holds, checked; raises `ProtocolError` for one the hub never sends.

    A delete carries the key's last stored content, or no record when every field is null.
    """
    op = _required(row, OP)
    if op not in _OPS:
        raise ProtocolError(f"a change's operation is {op}")
    record: dict[str, object] | None = {name: value_in(field, row[name]) for name, field in fields.items()}
    if op == "delete" and all(value is None for value in record.values()):
        record = None  # a delete without the key's last content
    return Change(
        _required(row, CHANGE_ID),
        op,
        _required(row, KEY),
        record,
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
    table = read_table(data, cap, _HUB)
    fields = {field.name: field for field in table.schema if field.name not in _HUB}
    return [_change(row, fields) for row in rows_of(table)]


@dataclass(frozen=True)
class SentPiece:
    """A piece a route sent its destination, as the ledger keeps it: its change id, op, key and record."""

    change_id: str
    op: Op
    key: str
    record: Mapping[str, object] | None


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


def encode_outcomes(pieces: Sequence[Change], outcomes: Mapping[str, Outcome], skipped: Sequence[str] = ()) -> bytes:
    """The pieces sent, each with its outcome from `outcomes` (by change id), then the `skipped` source keys, as one Arrow IPC stream.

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
            None if piece.record is None else json.dumps(piece.record, default=str, sort_keys=True),
            None,
        )
        for piece in pieces
    ]
    rows += [(None,) * len(_PIECE_COLUMNS) + (key,) for key in skipped]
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
    """A host's answer to a block: each piece sent with its outcome, and the source keys its transforms skipped."""

    outcomes: list[CrossingOutcome]
    skipped: list[str]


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
    """The outcomes of a block with the pieces sent, and the source keys skipped, as the host sent them (a stream even for none).

    Raises `ProtocolError` for a body that is not Arrow IPC, has a column other than the
    outcomes', lacks one, holds more than `cap` bytes once read, an outcome without its piece
    or status, a piece no host sends, or a skipped key on a row with a piece.
    """
    table = read_table(data, cap, _OUTCOME_COLUMNS)
    if other := [name for name in table.schema.names if name not in _OUTCOME_COLUMNS]:
        raise ProtocolError(f"the outcomes' column {other[0]} is not one a host writes")
    answer = BlockAnswer([], [])
    for row in rows_of(table):
        if row["skipped_key"] is None:
            answer.outcomes.append(_outcome(row))
        elif any(row[name] is not None for name in _PIECE_COLUMNS):
            raise ProtocolError("a skipped key crossed with a piece")
        else:
            answer.skipped.append(row["skipped_key"])
    return answer
