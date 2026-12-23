"""The approval gate of the in-memory engine: what of a delivery waits for a person, and what goes (approval-gate).

A delivery is judged as a worker judges one, by the same rules (`fcon_sdk.core.gate_judging`), under
the policy its flow gives the route; there is no operator here. `Gate.waits_whole` first decides
what needs the whole delivery and holds it when it waits as one; `Gate.block` then gives what of a
block goes, and puts what waits in the store, with the later changes of what already waits behind
it. Each block is shaped once, when it is first asked for, so a retry sends what was judged.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta

from fcon_sdk.changes import Change, Record, Retry
from fcon_sdk.connectors import implements
from fcon_sdk.core.current_values import current_values
from fcon_sdk.core.gate import NoRecord, Piece
from fcon_sdk.core.gate_judging import (
    EVERY_DELIVERY,
    MASS_DELETE,
    Holdings,
    Judged,
    Tally,
    Verdict,
    asks,
    can_be_mass_delete,
    group_of,
    judge,
    needs_current,
    needs_whole,
)
from fcon_sdk.core.gate_policy import MOST_RECORDS
from fcon_sdk.core.keys import block_key, change_id, idem_key, key_of
from fcon_sdk.core.preconditions import declared, saying_yes
from fcon_sdk.core.route_pieces import block_pieces
from fcon_sdk.engine.results import CurrentIs, Hold
from fcon_sdk.engine.route_work import Sending
from fcon_sdk.engine.store import Behind, Delivery, Entry, Kept, KeptBlock, TakenOut

EVERY_CHANGE = "every change needs approval"


class CannotReadError(Exception):
    """The destination could not be asked what it has: a passing error, with the wait it asked for, if it did."""

    def __init__(self, reason: str, after: timedelta | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.after = after


@dataclass(frozen=True)
class _Known:
    """What the destination has of a piece, None when it lacks it, and how that is known."""

    record: Record | None
    current_is: CurrentIs


@dataclass(frozen=True)
class _Shaped:
    """A block as the route would send it: its pieces, each as it is judged, and the changes that wait behind another.

    `known` is what the destination has of each piece, where judging needed it.
    """

    pieces: tuple[Change, ...]
    undeleted: tuple[str, ...]
    judged_as: Mapping[str, Piece]
    known: Mapping[str, _Known]
    behind: tuple[Behind, ...]


@dataclass(frozen=True)
class ToSend:
    """What of a block goes now: its pieces, and the source keys whose delete the destination skips."""

    pieces: tuple[Change, ...]
    undeleted: tuple[str, ...]


class Gate:
    """One delivery through its route's approval gate."""

    def __init__(self, sending: Sending, delivery: Delivery) -> None:
        self._sending = sending
        self._store = sending.store
        self._delivery = delivery
        self._policy = sending.approval
        self._verdict = Verdict()
        self._shaped: dict[int, _Shaped] = {}
        # What waited before this delivery: what it takes out itself holds back nothing else of it.
        waiting = self._store.waiting.get(sending.route_id, [])
        behind = self._store.behind.get(sending.route_id, [])
        self._waiting_keys = {each.key for each in waiting} | {each.entry.key for each in behind}
        self._waiting_groups = {each.kept.group for each in waiting} - {None}

    # The whole delivery, before its first write.

    def waits_whole(self) -> bool:
        """Judges what needs the whole delivery; holds it, saying why, when it waits as one."""
        replaces = self._sending.replaces_slices
        pieces = self._pieces_there()
        there = Holdings(len(pieces), frozenset(pieces))
        at_most = 0
        if can_be_mass_delete(self._policy, MOST_RECORDS):
            at_most = len(pieces) if replaces else self._most_deletes()
        if not needs_whole(self._policy, at_most, replaces_slices=replaces):
            return False
        tally = Tally(self._policy, replaces_slices=replaces)
        for number in range(len(self._delivery.blocks)):
            for change, piece in self._shape(number).judged_as.items():
                tally.add(key_of(change), piece)
        self._verdict = tally.verdict(there)
        removed = sorted(tally.removed(there))
        if removed and self._verdict.mass_delete is not None:
            self._delivery.matched[MASS_DELETE] += len(removed)
        if self._verdict.is_whole:
            self._hold_whole([each for key in removed for each in pieces[key]])
        return self._verdict.is_whole

    def _pieces_there(self) -> dict[str, list[str]]:
        """What the destination has of the slice, as far as the route sent it: the change ids of each source key's pieces."""
        pieces: dict[str, list[str]] = {}
        for each in self._store.sent_to(self._sending.route_id, self._delivery.version.partition_key):
            pieces.setdefault(key_of(each), []).append(each)
        return pieces

    def _most_deletes(self) -> int:
        """The most records the delivery could delete: its deletes, and with transforms every record of it."""
        shaping = self._sending.shaping
        may_delete = bool(shaping.transforms or shaping.table_transforms)
        return sum(1 for block in self._delivery.blocks for entry in block if may_delete or entry.op == "delete")

    def _hold_whole(self, removed: Sequence[str]) -> None:
        """Keeps the delivery to wait as one, with the records its slice would lose, which are shown and never sent."""
        delivery, verdict = self._delivery, self._verdict
        blocks = [self._shape(number) for number in range(len(delivery.blocks))]
        delivery.kept = tuple(KeptBlock(tuple(self._kept(each, self._judge(each))), each.undeleted) for each in blocks)
        rule = None if verdict.mass_delete is None else MASS_DELETE
        why = verdict.mass_delete or verdict.why or EVERY_DELIVERY
        delivery.removed = tuple(
            Hold(key_of(each), "delete", why, rule, each, current=self._last_sent(each).record, current_is="last sent")
            for each in removed
        )
        delivery.state, delivery.reason = "held", verdict.why

    # One block.

    def block(self, number: int) -> ToSend:
        """What of the block goes now; the rest is put to wait.

        On a route that replaces slices the block goes whole, since its delivery did not wait.
        """
        shaped = self._shape(number)
        said = self._judge(shaped)
        waits = {} if self._sending.replaces_slices else {each: judged for each, judged in said.items() if judged.waits}
        route_id = self._sending.route_id
        taken = [TakenOut(each, self._delivery) for each in self._kept(shaped, waits)]
        self._store.waiting.setdefault(route_id, []).extend(taken)
        self._store.behind.setdefault(route_id, []).extend(shaped.behind)
        return ToSend(tuple(each for each in shaped.pieces if each.change_id not in waits), shaped.undeleted)

    def _shape(self, number: int) -> _Shaped:
        """What the route makes of the block, without the changes that follow a waiting one.

        A record that follows a waiting group waits as a whole, even when only one of its pieces is of the group.
        """
        if number in self._shaped:
            return self._shaped[number]
        entries = self._delivery.blocks[number]
        behind = {entry.key: Behind(entry, self._delivery) for entry in entries if entry.key in self._waiting_keys}
        key = block_key(self._delivery.id, number)
        sources = [self._source(entry, key) for entry in entries if entry.key not in behind]
        made = block_pieces(sources, self._sending.shaping, self._sending.ctx, key)
        compares = needs_current(self._policy) or bool(self._waiting_groups)
        known = self._known(made.sent) if compares else {}
        judged_as = self._as_judged(made.sent, known)
        if self._waiting_groups:
            groups = {each: group_of(self._policy, piece) for each, piece in judged_as.items()}
            late = {key_of(each): group for each, group in groups.items() if group in self._waiting_groups}
            behind |= {each.key: Behind(each, self._delivery, late[each.key]) for each in entries if each.key in late}
        pieces = tuple(each for each in made.sent if key_of(each.change_id) not in behind)
        judged_as = {each.change_id: judged_as[each.change_id] for each in pieces}
        self._shaped[number] = _Shaped(pieces, made.undeleted, judged_as, known, tuple(behind.values()))
        return self._shaped[number]

    def _source(self, entry: Entry, key: str) -> Change:
        """The change as the route's transforms get it, with its record's stored pieces."""
        pieces = dict(self._store.pieces(self._sending.route_id, entry.key))
        piece = change_id(entry.key)
        return Change(piece, entry.op, entry.key, entry.record, idem_key(key, piece), pieces)

    def _as_judged(self, pieces: Sequence[Change], known: Mapping[str, _Known]) -> dict[str, Piece]:
        """Each piece as the policy judges it: beside what the destination has, with what the flow's preconditions say."""
        preconditions = declared(self._sending.route, sorted(asks(self._policy)))
        judged_as: dict[str, Piece] = {}
        for each in pieces:
            current = known[each.change_id].record if each.change_id in known else NoRecord.NOT_KNOWN
            said = saying_yes(preconditions, each, self._sending.ctx)
            there = NoRecord.NOT_THERE if current is None else current
            judged_as[each.change_id] = Piece(each.op, each.record, there, said)
        return judged_as

    def _judge(self, shaped: _Shaped) -> dict[str, Judged]:
        """What the policy says of each piece of the block; what its rules matched is counted on the delivery."""
        replaces = self._sending.replaces_slices
        said = {
            each: judge(self._policy, self._verdict, piece, clears_absent=replaces)
            for each, piece in shaped.judged_as.items()
        }
        self._delivery.matched.update(rule for judged in said.values() for rule in judged.matched)
        return said

    def _kept(self, shaped: _Shaped, waits: Mapping[str, Judged]) -> list[Kept]:
        """The block's pieces that wait, as they would be sent, each with what an approver is shown of it."""
        pieces = [each for each in shaped.pieces if each.change_id in waits]
        known = shaped.known or self._shown(pieces)
        kept: list[Kept] = []
        for each in pieces:
            judged, there = waits[each.change_id], known[each.change_id]
            hold = Hold(
                key_of(each.change_id),
                each.op,
                self._why(judged),
                judged.rule,
                each.change_id,
                each.record,
                there.record,
                there.current_is,
            )
            kept.append(Kept(each, hold, judged.group))
        return kept

    def _why(self, judged: Judged) -> str:
        """Why the piece waits: what matched, else what makes it wait with others."""
        if judged.why is not None:
            return judged.why
        if self._verdict.is_whole:
            return self._verdict.why or EVERY_DELIVERY
        return EVERY_CHANGE if judged.rule is None else f"its group waits, by the rule {judged.rule}"

    # What the destination has.

    def _known(self, pieces: Sequence[Change]) -> dict[str, _Known]:
        """What the destination has of each piece: read from it, else what the route last sent it.

        Raises `CannotReadError` when it could not be read.
        """
        destination = self._sending.destination
        read: Mapping[str, Record | None] = {}
        if pieces and implements(destination, "current"):
            try:
                read = current_values(destination, self._sending.ctx, pieces)
            except Retry as err:
                raise CannotReadError(err.reason or "the destination could not be read", err.after) from None
            except Exception as err:
                raise CannotReadError(f"{type(err).__name__}: {err}") from err
        return {
            each.change_id: _Known(read[each.change_id], "read")
            if each.change_id in read
            else self._last_sent(each.change_id)
            for each in pieces
        }

    def _shown(self, pieces: Sequence[Change]) -> dict[str, _Known]:
        """What the destination has of pieces no rule compared with it, so an approver sees it; when it can't be read, what was last sent."""
        try:
            return self._known(pieces)
        except CannotReadError:
            return {each.change_id: self._last_sent(each.change_id) for each in pieces}

    def _last_sent(self, change: str) -> _Known:
        """What the route last sent of the piece; None when it sent none, or deleted it since."""
        slice_key = self._delivery.version.partition_key
        return _Known(self._store.last_sent(self._sending.route_id, slice_key, change), "last sent")
