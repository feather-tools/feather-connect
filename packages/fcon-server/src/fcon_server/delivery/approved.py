"""What an approver let go, against what its destination has just before it is written (approval-gate, design decision 8).

`Approved` sends the changes of a delivery an approver let go, as they were kept, never shaped or judged
again. Each is compared with what the destination has now (`read_again`): one it has already is only
recorded, and one whose value changed waits again, with a whole delivery if it was approved as one.
The comparison itself is `fcon_sdk.core.gate_approved`'s.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import cast

from fcon_sdk.changes import ChangeBlock, Record
from fcon_sdk.core.gate import NoRecord, Piece
from fcon_sdk.core.gate_approved import CHANGED_SINCE, since_approved
from fcon_server.delivery import holding, kept, outgoing, sending, verdicts
from fcon_server.delivery.gate_blocks import LOG, AttemptBlocks, ReadBlock, origin_of
from fcon_server.delivery.gate_host import GateHost
from fcon_server.delivery.holding import ToHold
from fcon_server.delivery.kept import KeptChange, NewKeptBlock
from fcon_server.delivery.recording import Answer
from fcon_server.delivery.sending import BlockToSend
from fcon_server.delivery.verdicts import KeptVerdict
from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class ReadAgain:
    """What a block's approved changes meet at the destination now, by change id: those not named go."""

    already: frozenset[str] = frozenset()
    changed: Mapping[str, KeptChange] = field(default_factory=dict[str, KeptChange])  # each as it waits again


def _seen(change: KeptChange) -> Record | NoRecord:
    """What the approver was shown of the destination's record."""
    if change.current is not None:
        return change.current
    return NoRecord.NOT_KNOWN if change.known_from == "not known" else NoRecord.NOT_THERE


def read_again(
    host: GateHost, block: ChangeBlock, approved: Mapping[str, KeptChange], *, clears_absent: bool = False
) -> ReadAgain:
    """Reads the destination's records of the block's approved changes and compares each with what its approver saw.

    One the destination can't say goes, as do all where it can't be read. With `clears_absent`, the
    block replaces its slice, so the fields a write would clear are compared too (#202 item 13). Raises
    `CannotReadError` when the read failed: nothing is then written.
    """
    now = host.current(block) if block.changes else None
    if now is None:
        return ReadAgain()
    since = {
        each.change_id: since_approved(
            Piece(each.op, each.record, _seen(approved[each.change_id])),
            now[each.change_id],
            clears_absent=clears_absent,
        )
        for each in block.changes
        if each.change_id in now
    }
    already = frozenset(each for each, became in since.items() if became == "already there")
    changed = {
        each: replace(
            approved[each],
            current=cast(Record | None, host.mask.value(now[each])),
            known_from="destination",
            line=CHANGED_SINCE,
            why=CHANGED_SINCE,
        )
        for each, became in since.items()
        if became == "changed"
    }
    return ReadAgain(already, changed)


def _already_there(change: sending.Change) -> Answer:
    """The answer to an approved change the destination has already: nothing was sent."""
    return replace(Answer.to(change, "already_current"), sent_key=change.sent_key)


class Approved:
    """One attempt of a delivery an approver let go: its blocks are sent with `send`."""

    def __init__(self, blocks: AttemptBlocks) -> None:
        self._blocks = blocks
        self._already: set[str] = set()  # what the destination has already of a delivery approved as one

    def waits_again(self, on_held: Callable[[Transaction], None]) -> bool:
        """Holds a delivery approved as one once more when a value of it changed since; nothing of it goes then.

        A slice's replacement with a block written already is not read again: what the destination
        lacks then is what it removed itself (adversarial review, round 2).
        """
        numbers = self._blocks.numbers()
        if self._blocks.replaces_slice and len(numbers) < len(self._blocks.numbers(done_too=True)):
            return False
        changed: dict[str, KeptChange] = {}
        for number in numbers:
            again = self._read_again(self._blocks.read(BlockToSend(number, maybe_sent=False)))
            self._already |= again.already
            changed |= again.changed
        if changed:
            self._hold_again(numbers, changed, on_held)
        return bool(changed)

    def _hold_again(
        self, numbers: Sequence[int], changed: Mapping[str, KeptChange], on_held: Callable[[Transaction], None]
    ) -> None:
        """Keeps what is still to send of the approved delivery as it was, but for what changed, and holds it once more."""
        with self._blocks.store.transaction(self._blocks.context) as tx:
            blocks = [self._kept_again(tx, number, changed) for number in numbers]
            number = sending.block_count(tx, self._blocks.attempt)
            # What its slice would lose is in blocks of their own after the others.
            while (removals := self._kept_again(tx, number, changed)).row_count:
                blocks.append(removals)
                number += 1
            was = verdicts.kept_verdict(tx, self._blocks.delivery.id)
            if was is None:  # pragma: no cover - a delivery approved as it was kept has its verdict
                raise LookupError(self._blocks.delivery.id)
            again = KeptVerdict(replace(was.verdict, why=CHANGED_SINCE), was.policy)
            holding.hold_whole(tx, self._blocks.attempt, blocks, again)
            on_held(tx)
        LOG.info("%s waits whole again, %d change(s) of it: %s", self._blocks.named(), len(changed), CHANGED_SINCE)

    def _kept_again(self, tx: Transaction, number: int, changed: Mapping[str, KeptChange]) -> NewKeptBlock:
        """The delivery's kept block `number` as it is kept once more."""
        found = [
            each for block in kept.of_whole_delivery(tx, self._blocks.delivery.id, number) for each in block.changes
        ]
        return NewKeptBlock.of(number, [changed.get(each.change_id, each) for each in found])

    def send(self, block: BlockToSend) -> None:
        """Sends what an approver let go of a block, but for what changed since, which waits again, and what is there already.

        A delivery approved as one was compared as a whole before its first write.
        """
        read = self._blocks.read(block)
        again = (
            self._read_again(read) if self._blocks.delivery.content == "kept" else ReadAgain(frozenset(self._already))
        )
        # A slice's replacement is written whole: a record left out would be removed.
        already = frozenset[str]() if self._blocks.replaces_slice else again.already
        stays = {*already, *again.changed, *self._blocks.taken_out}
        by_id = {change.change_id: change for change in read.changes}
        answers = [_already_there(change) for change in read.changes if change.change_id in already]
        answers += [outgoing.undeleted_answer(change) for change in read.of.undeleted]
        approved = read.of.approved or {}
        to_hold = [
            ToHold(kept_again, approved[each].group, origin_delivery_id=origin_of(by_id[each]))
            for each, kept_again in again.changed.items()
        ]
        going = tuple(each for each in read.block.changes if each.change_id not in stays)
        self._blocks.write(read, block, going, to_hold, answers)

    def _read_again(self, read: ReadBlock) -> ReadAgain:
        """What the block's approved changes, those that wait again already aside, meet at the destination now."""
        approved = {each: kept_as.change for each, kept_as in (read.of.approved or {}).items()}
        left = tuple(each for each in read.block.changes if each.change_id not in self._blocks.taken_out)
        with self._blocks.kept_alive():
            block = replace(read.block, changes=left)
            return read_again(self._blocks.host, block, approved, clears_absent=self._blocks.replaces_slice)
