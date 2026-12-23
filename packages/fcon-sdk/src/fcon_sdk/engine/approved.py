"""Sending what an approver let go in the in-memory engine, as it was kept: never shaped or judged again (approval-gate)."""

from dataclasses import replace

from fcon_sdk.changes import Change
from fcon_sdk.core.keys import block_key, idem_key, key_of
from fcon_sdk.engine.route_work import Sending, ToSend
from fcon_sdk.engine.store import Delivery, KeptBlock


class Approved:
    """One delivery an approver let go."""

    def __init__(self, sending: Sending, delivery: Delivery, kept: tuple[KeptBlock, ...]) -> None:
        self._sending = sending
        self._delivery = delivery
        self._kept = kept

    @property
    def block_count(self) -> int:
        """How many blocks the delivery has."""
        return len(self._kept)

    def waits_whole(self) -> bool:
        """Never: an approver let it go."""
        return False

    def block(self, number: int) -> ToSend:
        """What of the block goes: all of it."""
        block = self._kept[number]
        key = block_key(self._delivery.id, number)
        pieces = [self._as_sent(each.piece, key) for each in block.pieces]
        return ToSend(tuple(pieces), block.undeleted)

    def _as_sent(self, piece: Change, key: str) -> Change:
        """The piece under its delivery's own idempotency key, with its record's stored pieces as they are now."""
        stored = dict(self._sending.store.pieces(self._sending.route_id, key_of(piece.change_id)))
        return replace(piece, idem_key=idem_key(key, piece.change_id), dest_ids=stored)
