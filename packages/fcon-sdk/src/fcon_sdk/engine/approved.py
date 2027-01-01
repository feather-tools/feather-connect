"""Sending what an approver let go in the in-memory engine: as it was kept, over the value that was seen (approval-gate, decision 8).

A delivery that waited whole, or one made of changes taken out of another, is never shaped or
judged again. Where the destination can say what it has, that is read once more before anything is
sent: a change it already has is not sent, and one whose value has changed since the approver saw it
waits again, with all of its delivery when that waited whole. The rule is `core.gate_approved`'s.
"""

from dataclasses import replace

from fcon_sdk.changes import Change, Record
from fcon_sdk.core.gate import NoRecord, Piece
from fcon_sdk.core.gate_approved import CHANGED_SINCE, since_approved
from fcon_sdk.core.keys import block_key, idem_key, key_of
from fcon_sdk.engine.known import read
from fcon_sdk.engine.route_work import Sending, ToSend
from fcon_sdk.engine.store import Delivery, Kept, KeptBlock, TakenOut


class Approved:
    """One delivery an approver let go."""

    def __init__(self, sending: Sending, delivery: Delivery, kept: tuple[KeptBlock, ...]) -> None:
        self._sending = sending
        self._delivery = delivery
        self._kept = kept
        self._there: set[str] = set()  # the change ids of what the destination already has

    @property
    def block_count(self) -> int:
        """How many blocks the delivery has."""
        return len(self._kept)

    def waits_whole(self) -> bool:
        """Reads what the destination has now; what changed since waits again, and this says whether all of the delivery does."""
        pieces = [each for block in self._kept for each in block.pieces]
        now = read(self._sending, [each.piece for each in pieces])
        replaces = self._sending.replaces_slices and self._delivery.kind != "changes"  # clears what it doesn't send
        since = {
            each.change_id: since_approved(_as_seen(each), now[each.change_id], clears_absent=replaces)
            for each in pieces
            if each.change_id in now
        }
        changed = {each for each, what in since.items() if what == "changed"}
        if not replaces:  # a slice's replacement goes whole, or what it leaves out would be removed
            self._there = {each for each, what in since.items() if what == "already there"}
        if not changed:
            return False
        again = [_again(each, now[each.change_id]) for each in pieces if each.change_id in changed]
        if self._delivery.released_from is None:
            by_id = {each.change_id: each for each in again}
            self._delivery.kept = tuple(
                replace(block, pieces=tuple(by_id.get(each.change_id, each) for each in block.pieces))
                for block in self._kept
            )
            self._delivery.state, self._delivery.reason = "held", CHANGED_SINCE
            return True
        waiting = self._sending.store.waiting.setdefault(self._sending.route_id, [])
        waiting += [TakenOut(each, self._delivery) for each in again]
        self._kept = tuple(
            replace(block, pieces=tuple(each for each in block.pieces if each.change_id not in changed))
            for block in self._kept
        )
        return False

    def block(self, number: int) -> ToSend:
        """What of the block goes, and what of it the destination already has."""
        block = self._kept[number]
        key = block_key(self._delivery.id, number)
        pieces = [self._as_sent(each.piece, key) for each in block.pieces]
        return ToSend(
            tuple(each for each in pieces if each.change_id not in self._there),
            block.undeleted,
            tuple(each for each in pieces if each.change_id in self._there),
        )

    def _as_sent(self, piece: Change, key: str) -> Change:
        """The piece under its delivery's own idempotency key, with its record's stored pieces as they are now."""
        stored = dict(self._sending.store.pieces(self._sending.route_id, key_of(piece.change_id)))
        return replace(piece, idem_key=idem_key(key, piece.change_id), dest_ids=stored)


def _as_seen(kept: Kept) -> Piece:
    """The piece beside what the approver saw of it."""
    current = NoRecord.NOT_THERE if kept.hold.current is None else kept.hold.current
    return Piece(kept.piece.op, kept.piece.record, current)


def _again(kept: Kept, now: Record | None) -> Kept:
    """The piece as it waits again: beside what the destination has now, saying that it changed."""
    return replace(kept, hold=replace(kept.hold, reason=CHANGED_SINCE, current=now, current_is="read"))
