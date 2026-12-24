"""An approval holds only for the value the approver saw (approval-gate, design decision 8; `fcon_core`).

Just before an approved change is written, a sender reads what the destination has now and asks
`since_approved`: still as the approver saw it, already as the change would make it, or changed,
when the change waits again (`CHANGED_SINCE` says why). Pure: never asks a destination, never logs.
"""

from collections.abc import Mapping
from typing import Literal

from fcon_sdk.boundary.secrets import MASK
from fcon_sdk.changes import Record
from fcon_sdk.core.gate import NoRecord, Piece, is_same

CHANGED_SINCE = "changed at the destination since it was approved"

type Since = Literal["as seen", "already there", "changed"]


def _is_as_seen(sent: Mapping[str, object], seen: Record, now: Record) -> bool:
    """Whether each field sent has the value the approver saw; one not known, then or now, or masked, tells no difference."""
    compared = [name for name in sent if name in seen and name in now and MASK not in str(seen[name])]
    return all(is_same(seen[name], now[name]) for name in compared)


def _is_made(piece: Piece, now: Record | None) -> bool:
    """Whether the destination is already as the piece would make it."""
    if piece.op == "delete" or now is None:
        return piece.op == "delete" and now is None
    sent = piece.record or {}
    return all(name in now and is_same(value, now[name]) for name, value in sent.items())


def since_approved(piece: Piece, now: Record | None) -> Since:
    """What became of the approved piece's record at the destination, which has `now`, None for no record.

    The piece's `current` is what the approver saw. Only the fields it sends are compared, so for a
    delete only whether the record is there.
    """
    match piece.current:
        case NoRecord.NOT_KNOWN:
            return "already there" if _is_made(piece, now) else "as seen"
        case NoRecord.NOT_THERE:
            is_as_seen = now is None and piece.op == "upsert"
        case seen:
            # A delete sends no field, whatever content of the record it carries.
            sent = {} if piece.op == "delete" else piece.record or {}
            is_as_seen = now is not None and _is_as_seen(sent, seen, now)
    if is_as_seen:
        return "as seen"
    return "already there" if _is_made(piece, now) else "changed"
