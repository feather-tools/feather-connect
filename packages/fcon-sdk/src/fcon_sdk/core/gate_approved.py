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


def _is_as_seen(sent: Mapping[str, object], seen: Record, now: Record, *, clears_absent: bool) -> bool:
    """Whether each field the write changes has the value the approver saw; a masked one tells no difference.

    Without `clears_absent` those are the fields sent, and one not known, then or now, tells no
    difference. With it, the write clears every field it does not send, so every field seen or there now
    is compared, a missing one as empty (#202 item 13).
    """
    if clears_absent:
        names = {*sent, *seen, *now}
        return all(is_same(seen.get(name), now.get(name)) for name in names if MASK not in str(seen.get(name)))
    compared = [name for name in sent if name in seen and name in now and MASK not in str(seen[name])]
    return all(is_same(seen[name], now[name]) for name in compared)


def _is_made(piece: Piece, now: Record | None, *, clears_absent: bool) -> bool:
    """Whether the destination is already as the piece would make it; with `clears_absent`, every field not sent empty."""
    if piece.op == "delete" or now is None:
        return piece.op == "delete" and now is None
    sent = piece.record or {}
    if clears_absent and any(value is not None for name, value in now.items() if name not in sent):
        return False
    return all(name in now and is_same(value, now[name]) for name, value in sent.items())


def since_approved(piece: Piece, now: Record | None, *, clears_absent: bool = False) -> Since:
    """What became of the approved piece's record at the destination, which has `now`, None for no record.

    The piece's `current` is what the approver saw. Only the fields it sends are compared, so for a
    delete only whether the record is there; with `clears_absent`, on a route that replaces slices, the
    fields it would clear too.
    """
    match piece.current:
        case NoRecord.NOT_KNOWN:
            return "already there" if _is_made(piece, now, clears_absent=clears_absent) else "as seen"
        case NoRecord.NOT_THERE:
            is_as_seen = now is None and piece.op == "upsert"
        case seen:
            # A delete sends no field, whatever content of the record it carries.
            sent = {} if piece.op == "delete" else piece.record or {}
            is_as_seen = now is not None and _is_as_seen(sent, seen, now, clears_absent=clears_absent)
    if is_as_seen:
        return "as seen"
    return "already there" if _is_made(piece, now, clears_absent=clears_absent) else "changed"
