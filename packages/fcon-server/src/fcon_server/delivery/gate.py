"""The approval gate of a delivery being sent: what of it waits for a person, and what goes (approval-gate, decisions 1 to 4, 6, 7).

Every sender asks `judged` once its attempt has started. Nothing to judge gives None, and each block
goes in one go, as without a gate. Else the answer is "held", the delivery kept whole and waiting,
or a `Gate`, whose `send` shapes each block, judges its pieces, commits what waits and only then
has the rest written. What an approver let go is sent by the same `send`, as it was kept, never
shaped or judged again, but only over the value the approver saw (`approved`): else it waits once more. Where a verdict needs the whole delivery, it is shaped once in full first,
and shaped again to be sent, so no more than a block of it is ever in memory.

How the route's package is reached is the sender's: a `gate_host.GateHost`. What is decided is
`fcon_sdk.core.gate_judging`'s, how it is held `holding`'s. Its log, `fcon.approvals`, has counts and
rules' names, never a key or a value.
"""

import logging
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import count
from typing import Literal, cast
from uuid import UUID

from fcon_sdk.boundary.judging import ShapedBlock
from fcon_sdk.changes import Change, ChangeBlock, Outcomes, Record
from fcon_sdk.core.gate import NoRecord, Piece
from fcon_sdk.core.gate_approved import CHANGED_SINCE
from fcon_sdk.core.gate_judging import (
    EVERY_DELIVERY,
    MASS_DELETE,
    Judged,
    Tally,
    Verdict,
    asks,
    can_be_mass_delete,
    judge,
    judges_pieces,
    needs_current,
    needs_whole,
    waiting_group,
)
from fcon_sdk.core.gate_policy import BY_SLICE, MOST_RECORDS, Policy
from fcon_sdk.core.keys import change_id, key_of
from fcon_server.delivery import (
    behind,
    holding,
    holdings,
    kept,
    ledger,
    outgoing,
    parents,
    recording,
    sending,
    verdicts,
)
from fcon_server.delivery.approved import ReadAgain, read_again
from fcon_server.delivery.gate_host import CannotReadError, GateHost, Written
from fcon_server.delivery.holding import ToHold
from fcon_server.delivery.holdings import SliceHoldings
from fcon_server.delivery.kept import KeptChange, KnownFrom, NewKeptBlock
from fcon_server.delivery.last_sent import last_sent
from fcon_server.delivery.ledger import Delivery
from fcon_server.delivery.order import Started
from fcon_server.delivery.recording import Answer
from fcon_server.delivery.routes import Route, route
from fcon_server.delivery.sending import BlockOfChanges, BlockToSend
from fcon_server.delivery.verdicts import KeptVerdict
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store, Transaction

_log = logging.getLogger("fcon.approvals")

HOLDS_A_SECRET = "it needs approval and holds a secret of the connection, so it can't be kept to wait"  # noqa: S105  # a reason
NOT_SEEN = "it was approved before its changes could be shown"


class CannotKeepError(Exception):
    """A slice's replacement needs approval but holds a secret, which is never stored: the delivery fails, lasting."""


@dataclass(frozen=True)
class _Known:
    """What the destination has of a piece, as far as known: None when it lacks it, or when it is not known."""

    record: Record | None
    known_from: KnownFrom

    @property
    def as_current(self) -> Record | NoRecord:
        """As a rule compares with it."""
        if self.record is not None:
            return self.record
        return NoRecord.NOT_KNOWN if self.known_from == "not known" else NoRecord.NOT_THERE


_NOT_KNOWN = _Known(None, "not known")


@dataclass(frozen=True)
class _Read:
    """A block of the delivery as it is stored: its changes, those that go once children without a parent are out, and as sent."""

    of: BlockOfChanges
    changes: list[sending.Change]
    block: ChangeBlock

    @property
    def is_whole(self) -> bool:
        """Whether nothing was left out of it, so a block left with no piece says its slice is empty."""
        return not self.of.replaced and len(self.changes) == len(self.of.changes)


@dataclass(frozen=True)
class _Looked:
    """A block read and shaped, and what the destination has of its pieces, where judging them needs it."""

    read: _Read
    shaped: ShapedBlock
    known: Mapping[str, _Known]


@dataclass(frozen=True)
class _JudgedPiece:
    """A piece, what the policy says of it and what the destination has."""

    piece: Change
    said: Judged
    known: _Known


@dataclass(frozen=True)
class _Counted:
    """What judging a whole delivery found: the verdict, and what the destination has of the slice that its replacement removes."""

    verdict: Verdict
    removed: list[str] = field(default_factory=list[str])  # the change ids of each removed record's pieces


type Held = Literal["held"]


def judged(
    store: Store, context: Context, attempt: Started, host: GateHost, on_held: Callable[[Transaction], None]
) -> Held | Gate | None:
    """What waits of the started delivery for a person, before anything of it is sent.

    None when nothing of it is judged: each block then goes in one go. "held" when it waits whole:
    it is kept, moved to held and its attempt ended, in one transaction with `on_held`, what the
    sender ends with it. Else the gate to send each of its blocks with. Raises what the host
    raises, `CannotReadError`, and `CannotKeepError`.
    """
    with store.transaction(context) as tx:
        delivery = ledger.read(tx, attempt.delivery_id)
        if delivery.state == "reversing":
            return None
        found = route(tx, delivery.route_id)
        approval = "as kept" if delivery.content == "kept" else verdicts.approval_of(tx, delivery)
        gate = Gate(store, context, attempt, host, found, delivery)
        gate.taken_out = sending.taken_out(tx, delivery.id)
        may_follow = behind.may_follow(tx, delivery)
        gate.waiting_groups = behind.waiting_groups(tx, delivery) if may_follow else {}
        may_leave_out = bool(gate.taken_out) or may_follow
        is_judged = approval == "none" and (gate.needs_whole(tx) or judges_pieces(found.policy) or may_leave_out)
    if approval == "as kept":
        return "held" if delivery.content != "kept" and gate.waits_again(on_held) else gate
    if approval == "not seen":
        gate.hold_whole(gate.count(), on_held, because=NOT_SEEN)
        return "held"
    if not is_judged:
        return None
    if gate.is_whole_needed and gate.waits_whole(on_held):
        return "held"
    return gate if judges_pieces(found.policy) or may_leave_out or gate.verdict.mass_delete is not None else None


class Gate:
    """One attempt of a delivery through its route's approval gate; made by `judged`."""

    def __init__(  # noqa: PLR0913  # the attempt, how its package is reached, and what the ledger says of both
        self, store: Store, context: Context, attempt: Started, host: GateHost, found: Route, delivery: Delivery
    ) -> None:
        self._store = store
        self._context = context
        self._attempt = attempt
        self._host = host
        self._route = found
        self._delivery = delivery
        self._policy: Policy = found.policy
        self._holdings: SliceHoldings | None = None
        self.taken_out: set[str] = set()  # the change ids an earlier attempt took out
        self.waiting_groups: dict[str, int] = {}  # the slice's groups that wait, each with the commit it waits from
        self._already: set[str] = set()  # what the destination has already of a delivery approved as one
        self.is_whole_needed = False
        self.verdict = Verdict()

    # The whole delivery, before its first write.

    def needs_whole(self, tx: Transaction) -> bool:
        """Whether the delivery has to be judged whole, told from what it could delete at most."""
        at_most: int | None = 0
        if can_be_mass_delete(self._policy, MOST_RECORDS):
            at_most = self._what_is_there(tx).held.count if self._route.replaces_slices else self._most_deletes(tx)
        self.is_whole_needed = needs_whole(self._policy, at_most, replaces_slices=self._route.replaces_slices)
        return self.is_whole_needed

    def _most_deletes(self, tx: Transaction) -> int:
        """The most records the delivery could delete: its deletes, and with transforms every record of it."""
        return sending.count_changes(tx, self._attempt, deletes_only=not self._route.has_transforms)

    def _what_is_there(self, tx: Transaction) -> SliceHoldings:
        """What the destination has of the slice, read once per attempt."""
        if self._holdings is None:
            read = holdings.replaced if self._route.replaces_slices else holdings.referenced
            self._holdings = read(tx, self._delivery)
        return self._holdings

    def waits_whole(self, on_held: Callable[[Transaction], None]) -> bool:
        """Judges the whole delivery, unless an earlier attempt did under the same policy; holds it when it waits as one."""
        with self._store.transaction(self._context) as tx:
            earlier = verdicts.kept_verdict(tx, self._delivery.id)
        if earlier is not None and earlier.policy == self._policy.fingerprint:
            self.verdict = earlier.verdict
            return False
        counted = self.count()
        if counted.verdict.is_whole:
            self.hold_whole(counted, on_held)
            return True
        self.verdict = counted.verdict
        with self._store.transaction(self._context) as tx:
            sending.renew(tx, self._attempt)
            verdicts.keep_verdict(tx, self._delivery.id, KeptVerdict(counted.verdict, self._policy.fingerprint))
            verdicts.add_matched(tx, self._delivery.id, self._matched_by_removal(counted))
        return False

    def count(self) -> _Counted:
        """Shapes the whole delivery, writing nothing, and decides what waits of it as a whole.

        A replacement is compared with what its slice had, so the blocks an earlier attempt sent count too.
        """
        tally = Tally(self._policy, replaces_slices=self._route.replaces_slices)
        for number in self._numbers(done_too=self._route.replaces_slices):
            looked = self._look_at(BlockToSend(number, maybe_sent=False))
            for piece in looked.shaped.pieces:
                tally.add(key_of(piece.change_id), _as_piece(piece, looked.shaped, looked.known))
        with self._store.transaction(self._context) as tx:
            there = self._what_is_there(tx)
        removed = [each for key in sorted(tally.removed(there.held)) for each in there.pieces[key]]
        return _Counted(tally.verdict(there.held), removed)

    def _numbers(self, *, done_too: bool = False) -> list[int]:
        """The numbers of the delivery's blocks still to send, or of every one."""
        with self._store.transaction(self._context) as tx:
            if done_too:
                return list(range(sending.block_count(tx, self._attempt)))
            return [block.number for block in sending.blocks_to_send(tx, self._attempt)]

    @staticmethod
    def _matched_by_removal(counted: _Counted) -> Counter[str]:
        """How many records a mass delete removes by replacing the slice, which no piece says."""
        removed = {key_of(each) for each in counted.removed}
        return Counter({MASS_DELETE: len(removed)} if counted.verdict.mass_delete is not None and removed else {})

    def hold_whole(
        self, counted: _Counted, on_held: Callable[[Transaction], None], *, because: str = EVERY_DELIVERY
    ) -> None:
        """Keeps every change of the delivery still to send and holds it, for `because` when its policy gives no reason."""
        verdict = replace(counted.verdict, is_whole=True, why=counted.verdict.why or because)
        matched = self._matched_by_removal(counted)
        unkept: list[Answer] = []
        blocks: list[NewKeptBlock] = []
        numbers = self._numbers()
        for number in numbers:
            looked = self._look_at(BlockToSend(number, maybe_sent=False))
            changes = self._kept_of(looked, verdict, matched, unkept)
            blocks.append(NewKeptBlock.of(number, changes))
        blocks += self._removals(counted, verdict, max(numbers, default=-1) + 1)
        with self._store.transaction(self._context) as tx:
            recording.set_aside_unsent(tx, self._attempt, unkept)
            holding.hold_whole(tx, self._attempt, blocks, KeptVerdict(verdict, self._policy.fingerprint), matched)
            on_held(tx)
        count = sum(block.row_count for block in blocks)
        _log.info("%s waits whole, %d change(s): %s", self._named(), count, verdict.why)

    def _kept_of(
        self, looked: _Looked, verdict: Verdict, matched: Counter[str], unkept: list[Answer]
    ) -> list[KeptChange]:
        """The block's changes as they are kept; those holding a secret go to `unkept`, and what rules matched is counted."""
        read = looked.read
        pieces = self._judge_all(looked, verdict)
        held, secret = self._apart(pieces)
        held = self._with_what_is_there(read, held)
        unkept += [self._unkept(read, each) for each in secret]
        for each in pieces:
            matched.update(each.said.matched)
        undeleted = [
            replace(_kept_as(change, self._delivery), op="delete", record=None, role="undeleted")
            for change in _of_keys(read.changes, looked.shaped.undeleted)
        ]
        return [self._kept(read, each) for each in held] + undeleted

    def waits_again(self, on_held: Callable[[Transaction], None]) -> bool:
        """Holds a delivery approved as one once more when a value of it changed since; nothing of it goes then."""
        numbers = self._numbers()
        changed: dict[str, KeptChange] = {}
        for number in numbers:
            again = self._read_again(self._read(BlockToSend(number, maybe_sent=False)))
            self._already |= again.already
            changed |= again.changed
        if changed:
            self._hold_again(numbers, changed, on_held)
        return bool(changed)

    def _hold_again(
        self, numbers: Sequence[int], changed: Mapping[str, KeptChange], on_held: Callable[[Transaction], None]
    ) -> None:
        """Keeps what is still to send of the approved delivery as it was, but for what changed, and holds it once more."""
        with self._store.transaction(self._context) as tx:
            first_removal = sending.block_count(tx, self._attempt)
            blocks = [self._kept_again(tx, number, changed) for number in numbers]
            for number in count(first_removal):  # what its slice would lose, in blocks of their own after the others
                removals = self._kept_again(tx, number, changed)
                if not removals.row_count:
                    break
                blocks.append(removals)
            was = verdicts.kept_verdict(tx, self._delivery.id)
            verdict = Verdict(is_whole=True) if was is None else was.verdict
            again = KeptVerdict(replace(verdict, why=CHANGED_SINCE), self._policy.fingerprint)
            holding.hold_whole(tx, self._attempt, blocks, again)
            on_held(tx)
        _log.info("%s waits whole again, %d change(s) of it: %s", self._named(), len(changed), CHANGED_SINCE)

    def _kept_again(self, tx: Transaction, number: int, changed: Mapping[str, KeptChange]) -> NewKeptBlock:
        """The delivery's kept block `number` as it is kept once more."""
        found = [each for block in kept.of_whole_delivery(tx, self._delivery.id, number) for each in block.changes]
        return NewKeptBlock.of(number, [changed.get(each.change_id, each) for each in found])

    def _removals(self, counted: _Counted, verdict: Verdict, first: int) -> list[NewKeptBlock]:
        """The records the slice's replacement leaves out, in blocks of their own from number `first`: shown, never sent."""
        size = self._attempt.block_size
        why = verdict.mass_delete
        rule = None if why is None else MASS_DELETE
        with self._store.transaction(self._context) as tx:
            known = last_sent(tx, self._route.id, counted.removed)
        removed = [
            KeptChange(
                each,
                key_of(each),
                "delete",
                key_of(each),
                None,
                self._delivery.commit_number,
                0,
                0,
                current=self._masked(known.get(each)),
                known_from="last sent" if each in known else "not known",
                rule=rule,
                line=why,
                why=why,
                role="removed",
            )
            for each in counted.removed
        ]
        chunks = [removed[at : at + size] for at in range(0, len(removed), size)]
        return [NewKeptBlock.of(first + number, chunk) for number, chunk in enumerate(chunks)]

    # One block.

    def send(self, block: BlockToSend) -> None:
        """Sends one block: what waits of it is committed first, then the rest is written and answered.

        A block an approver let go is written as it was kept.
        """
        looked = self._look_at(block)
        read = looked.read
        if read.of.is_ready:
            self._send_approved(block, read)
            return
        pieces = self._judge_all(looked, self.verdict)
        # A slice's replacement goes whole or waits whole, and this one goes.
        holds = not self._route.replaces_slices
        waits = [each for each in pieces if holds and each.said.waits]
        going = [each for each in pieces if not (holds and each.said.waits)]
        held, secret = self._apart(waits)
        held = self._with_what_is_there(read, held)
        said = Counter(rule for each in going for rule in each.said.matched)
        answers = [self._unkept(read, each) for each in secret]
        answers += [outgoing.undeleted_answer(change) for change in _of_keys(read.changes, looked.shaped.undeleted)]
        to_hold = [self._to_hold(read, each) for each in held]
        self._write(read, block, tuple(each.piece for each in going), to_hold, answers, said)

    def _send_approved(self, block: BlockToSend, read: _Read) -> None:
        """Sends what an approver let go of a block, but for what changed since, which waits again, and what is there already.

        A delivery approved as one was compared as a whole before its first write.
        """
        again = self._read_again(read) if self._delivery.content == "kept" else ReadAgain(frozenset(self._already))
        # A slice's replacement is written whole: a record left out would be removed.
        already = frozenset[str]() if self._route.replaces_slices else again.already
        stays = {*already, *again.changed, *self.taken_out}
        by_id = {change.change_id: change for change in read.changes}
        answers = [_already_there(change) for change in read.changes if change.change_id in already]
        answers += [outgoing.undeleted_answer(change) for change in read.of.undeleted]
        approved = read.of.approved or {}
        to_hold = [
            ToHold(kept_again, approved[each].group, origin_delivery_id=_origin_of(by_id[each]))
            for each, kept_again in again.changed.items()
        ]
        going = tuple(each for each in read.block.changes if each.change_id not in stays)
        self._write(read, block, going, to_hold, answers)

    def _read_again(self, read: _Read) -> ReadAgain:
        """What the block's approved changes, those that wait again already aside, meet at the destination now."""
        approved = {each: kept_as.change for each, kept_as in (read.of.approved or {}).items()}
        left = tuple(each for each in read.block.changes if each.change_id not in self.taken_out)
        with self._kept_alive():
            return read_again(self._host, replace(read.block, changes=left), approved)

    def _write(  # noqa: PLR0913  # the block, what goes of it, what waits, and what is only recorded
        self,
        read: _Read,
        block: BlockToSend,
        going: tuple[Change, ...],
        to_hold: Sequence[ToHold],
        answers: Sequence[Answer],
        matched: Counter[str] | None = None,
    ) -> None:
        """Commits what waits, has the rest written, and records every answer."""
        clears_slice = self._route.replaces_slices and read.block.kind == "complete" and read.is_whole
        is_written = bool(going) or clears_slice
        with self._store.transaction(self._context) as tx:
            if is_written:
                sending.mark_block_started(tx, self._attempt, block.number)
            per_group = self._policy.mode == "by-group" and self._policy.group != BY_SLICE
            holding.take_out(tx, self._attempt, block.number, to_hold, per_group=per_group)
        written = Written((), Outcomes())
        if is_written:
            with self._kept_alive():
                written = self._host.write(replace(read.block, changes=going))
        given = [*outgoing.answers(read.changes, written.pieces, written.outcomes), *answers]
        with self._store.transaction(self._context) as tx:
            mask = self._host.mask.text
            replaced = read.of.replaced
            if recording.block_done(tx, self._attempt, block.number, given, replaced_before=replaced, mask=mask):
                verdicts.add_matched(tx, self._delivery.id, matched or Counter())
        if to_hold or not read.of.is_ready:
            self._log_block(block.number, len(going), to_hold)

    def _log_block(self, number: int, going: int, held: Sequence[ToHold]) -> None:
        """Logs how many of a judged block's changes go and wait, by rule."""
        by_rule = Counter(each.change.rule or "no rule" for each in held)
        rules = ", ".join(f"{rule} {count}" for rule, count in sorted(by_rule.items()))
        waiting = f"{len(held)} wait ({rules})" if held else "none waits"
        _log.info("%s, block %d: %d change(s) go, %s", self._named(), number, going, waiting)

    def _named(self) -> str:
        """The delivery as a log line names it, with its tenant."""
        return f"tenant {self._context.tenant_id}: delivery {self._delivery.id}"

    # What both share.

    def _kept_alive(self) -> sending.KeptAlive:
        """Keeps the attempt's lease while the host works."""
        return sending.KeptAlive(self._store, self._context, self._attempt)

    def _read(self, block: BlockToSend) -> _Read:
        """The block as it is stored, its lease renewed; children whose parent is not there wait, as without a gate.

        So does what follows a waiting change of its record. What an approver let go is sent whole:
        its parents are there, or it would not have been judged.
        """
        with self._store.transaction(self._context) as tx:
            sending.renew(tx, self._attempt)
            of = sending.block_changes(tx, self._attempt, block.number)
            changes = of.changes
            if not of.is_ready:
                changes = parents.split_children(tx, self._attempt, changes)
                changes = behind.split_followers(tx, self._attempt, changes)
            to_send = outgoing.change_block(tx, self._delivery, block.number, block.maybe_sent, changes)
        return _Read(of, changes, to_send)

    def _look_at(self, block: BlockToSend) -> _Looked:
        """The block read and shaped, with what the destination has of its pieces where judging needs it.

        What follows a waiting group is taken out, as it is only now that a piece's group is told. A
        block an approver let go is only read.
        """
        read = self._read(block)
        if read.of.is_ready:
            return _Looked(read, ShapedBlock(()), {})
        shaped = self._shape(read)
        is_compared = needs_current(self._policy) or bool(self.waiting_groups)
        looked = _Looked(read, shaped, self._look_up(read.block, shaped.pieces) if is_compared else {})
        return self._without_followers(looked) if self.waiting_groups else looked

    def _without_followers(self, looked: _Looked) -> _Looked:
        """The block without the records that follow a waiting group: each is taken out whole, to be shaped again later."""
        read, shaped = looked.read, looked.shaped
        commits = {change.key: change.commit_number for change in read.changes}
        groups: dict[str, str] = {}
        for piece in shaped.pieces:
            key = key_of(piece.change_id)
            later = {digest for digest, commit in self.waiting_groups.items() if commit <= commits[key]}
            digest = waiting_group(self._policy, _as_piece(piece, shaped, looked.known), later)
            if digest is not None:
                groups.setdefault(key, digest)
        if not groups:
            return looked
        with self._store.transaction(self._context) as tx:
            behind.take_out_followers(tx, self._attempt, read.changes, groups)
        going = [change for change in read.changes if change.key not in groups]
        pieces = tuple(piece for piece in shaped.pieces if key_of(piece.change_id) not in groups)
        block = replace(
            read.block, changes=tuple(each for each in read.block.changes if key_of(each.change_id) not in groups)
        )
        return replace(looked, read=replace(read, changes=going, block=block), shaped=replace(shaped, pieces=pieces))

    def _shape(self, read: _Read) -> ShapedBlock:
        """What the route's transforms make of the block."""
        if not read.block.changes:
            return ShapedBlock(())
        with self._kept_alive():
            return self._host.shape(read.block, asks(self._policy))

    def _look_up(self, block: ChangeBlock, pieces: Sequence[Change]) -> dict[str, _Known]:
        """What the destination has of each piece: asked of it, else what the route last sent it."""
        if not pieces:
            return {}
        with self._kept_alive():
            asked = self._host.current(replace(block, changes=tuple(pieces)))
        return self._with_last_sent(pieces, asked or {})

    def _with_last_sent(self, pieces: Sequence[Change], asked: Mapping[str, Record | None]) -> dict[str, _Known]:
        """What the destination said of each piece, and for those it did not, what the route last sent."""
        known = {each: _Known(record, "destination") for each, record in asked.items()}
        left = [piece.change_id for piece in pieces if piece.change_id not in known]
        if left:
            with self._store.transaction(self._context) as tx:
                sent = last_sent(tx, self._route.id, left)
            known |= {each: _Known(record, "last sent") for each, record in sent.items()}
        return known

    def _judge_all(self, looked: _Looked, verdict: Verdict) -> list[_JudgedPiece]:
        """What the policy says of each piece no earlier attempt took out, compared with what the destination has."""
        clears_absent = self._route.replaces_slices
        return [
            _JudgedPiece(
                piece,
                judge(
                    self._policy, verdict, _as_piece(piece, looked.shaped, looked.known), clears_absent=clears_absent
                ),
                looked.known.get(piece.change_id, _NOT_KNOWN),
            )
            for piece in looked.shaped.pieces
            if piece.change_id not in self.taken_out
        ]

    def _with_what_is_there(self, read: _Read, held: list[_JudgedPiece]) -> list[_JudgedPiece]:
        """The pieces that wait with what the destination has, so the approver sees it whatever held them.

        Where no rule compared with it, it is asked now; when that fails, what was last sent is shown.
        """
        if needs_current(self._policy):
            return held
        pieces = [each.piece for each in held]
        try:
            known = self._look_up(read.block, pieces)
        except CannotReadError:
            known = self._with_last_sent(pieces, {})
        return [replace(each, known=known.get(each.piece.change_id, _NOT_KNOWN)) for each in held]

    def _apart(self, held: Sequence[_JudgedPiece]) -> tuple[list[_JudgedPiece], list[_JudgedPiece]]:
        """The pieces that can be kept, and those holding a secret, which can't (decision 3).

        Raises `CannotKeepError` for one of those on a route that replaces slices, where a record
        left out would be removed.
        """
        can_be_kept = [each for each in held if not self._holds_a_secret(each.piece)]
        secret = [each for each in held if self._holds_a_secret(each.piece)]
        if secret and self._route.replaces_slices:
            raise CannotKeepError(f"{len(secret)} record(s) of the slice can't wait: {HOLDS_A_SECRET}")
        return can_be_kept, secret

    def _holds_a_secret(self, piece: Change) -> bool:
        """Whether masking would change the piece."""
        mask = self._host.mask
        return mask.text(piece.key) != piece.key or mask.value(piece.record) != piece.record

    def _masked(self, record: Record | None) -> Record | None:
        """The record with the connection's secrets masked."""
        return cast(Record | None, self._host.mask.value(record))

    def _to_hold(self, read: _Read, held: _JudgedPiece) -> ToHold:
        """The piece as it is held, with where its record first came from."""
        [source] = _of_keys(read.changes, [key_of(held.piece.change_id)])
        return ToHold(self._kept(read, held), held.said.group, held.said.matched, _origin_of(source))

    def _kept(self, read: _Read, held: _JudgedPiece) -> KeptChange:
        """The piece as it is kept, with what the approver is shown."""
        [source] = _of_keys(read.changes, [key_of(held.piece.change_id)])
        why = held.said.why
        return replace(
            _kept_as(source, self._delivery),
            change_id=held.piece.change_id,
            op=held.piece.op,
            sent_key=held.piece.key,
            record=held.piece.record,
            current=self._masked(held.known.record),
            known_from=held.known.known_from,
            rule=held.said.rule,
            line=held.said.line,
            why=None if why is None else self._host.mask.text(why),
        )

    def _unkept(self, read: _Read, held: _JudgedPiece) -> Answer:
        """The answer that sets a piece holding a secret aside, its record masked."""
        [source] = _of_keys(read.changes, [key_of(held.piece.change_id)])
        given = Answer.to(source, "refused", reason=HOLDS_A_SECRET)
        masked = self._masked(held.piece.record)
        return replace(given, change_id=held.piece.change_id, op=held.piece.op, payload=masked)


def _as_piece(piece: Change, shaped: ShapedBlock, known: Mapping[str, _Known]) -> Piece:
    """The piece as the policy judges it."""
    current = known.get(piece.change_id, _NOT_KNOWN).as_current
    return Piece(piece.op, piece.record, current, shaped.preconditions.get(piece.change_id, frozenset()))


def _origin_of(source: sending.Change) -> UUID | None:
    """The delivery the source change's record first came in, when it was released into this one."""
    return None if source.origin is None else source.origin.delivery_id


def _already_there(change: sending.Change) -> Answer:
    """The answer to an approved change the destination has already: nothing was sent."""
    return replace(Answer.to(change, "already_current"), sent_key=change.sent_key)


def _of_keys(changes: Sequence[sending.Change], keys: Sequence[str]) -> list[sending.Change]:
    """The source changes of these keys."""
    by_key = {change.key: change for change in changes}
    return [by_key[key] for key in keys]


def _kept_as(source: sending.Change, delivery: Delivery) -> KeptChange:
    """The source change as it would be kept: the record it came from is its version's, where it says so."""
    version_id = delivery.version_id if source.origin is None else source.origin.version_id
    where = (source.commit_number, source.block_number, source.row_index, version_id)
    return KeptChange(change_id(source.key), source.key, source.op, source.key, source.fields, *where)
