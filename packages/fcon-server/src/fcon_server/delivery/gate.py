"""The approval gate of a delivery being sent: what of it waits for a person, and what goes (approval-gate, decisions 1 to 4, 6, 7).

Every sender asks `judged` once its attempt has started. Nothing to judge gives None, and each block
goes in one go, as without a gate. Else the answer is "held", the delivery kept whole and waiting,
or a `Gate`, whose `send` shapes each block, judges its pieces, commits what waits and only then
has the rest written; for what an approver let go, an `Approved`, whose `send` neither shapes nor
judges. Where a verdict needs the whole delivery, it is shaped once in full first, and shaped again
to be sent, so no more than a block of it is ever in memory.

How the route's package is reached is the sender's: a `gate_host.GateHost`. What is decided is
`fcon_sdk.core.gate_judging`'s, how it is held `holding`'s. Its log, `fcon.approvals`, has counts and
rules' names, never a key or a value.
"""

import hashlib
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Literal, cast

from fcon_sdk.boundary.judging import ShapedBlock
from fcon_sdk.changes import Change, ChangeBlock, Record
from fcon_sdk.core.fingerprints import canonical_json
from fcon_sdk.core.gate import NoRecord, Piece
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
    whole_needs_current,
)
from fcon_sdk.core.gate_policy import MOST_RECORDS, Policy
from fcon_sdk.core.keys import change_id, key_of
from fcon_server.delivery import (
    behind,
    holding,
    holdings,
    ledger,
    outgoing,
    recording,
    sending,
    verdicts,
)
from fcon_server.delivery.approved import Approved
from fcon_server.delivery.gate_blocks import LOG, AttemptBlocks, ReadBlock, origin_of
from fcon_server.delivery.gate_host import CannotReadError, GateHost
from fcon_server.delivery.holding import ToHold
from fcon_server.delivery.holdings import SliceHoldings
from fcon_server.delivery.kept import KeptChange, KnownFrom, NewKeptBlock
from fcon_server.delivery.last_sent import last_sent
from fcon_server.delivery.ledger import Delivery
from fcon_server.delivery.order import Started
from fcon_server.delivery.recording import Answer
from fcon_server.delivery.routes import route
from fcon_server.delivery.sending import BlockToSend
from fcon_server.delivery.set_aside import rejected_keys
from fcon_server.delivery.verdicts import KeptVerdict
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store, Transaction

HOLDS_A_SECRET = "it needs approval and holds a secret of the connection, so it can't be kept to wait"  # noqa: S105  # a reason
REJECTED_BEFORE = "was rejected before, and sent again"


class CannotKeepError(Exception):
    """A slice's replacement needs approval but holds a secret, which is never stored: the delivery fails, lasting."""


class ShapedOtherwiseError(Exception):
    """A block's transforms answered otherwise when it was sent than when the delivery was judged whole: it fails, lasting.

    What was judged is not what would be written, so the verdict can't stand (Codex review, round 2).
    """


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
class _Looked:
    """A block read and shaped, and what the destination has of its pieces, where judging them needs it."""

    read: ReadBlock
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
type Sender = Gate | Approved  # what sends the blocks of a delivery the gate judges


def judged(
    store: Store, context: Context, attempt: Started, host: GateHost, on_held: Callable[[Transaction], None]
) -> Held | Sender | None:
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
        is_approved = delivery.content == "kept" or verdicts.is_approved(tx, delivery)
        blocks = AttemptBlocks(store, context, attempt, host, found, delivery)
        blocks.taken_out = sending.taken_out(tx, delivery.id)
        gate = Gate(blocks)
        may_follow = behind.may_follow(tx, delivery)
        gate.waiting_groups = behind.waiting_groups(tx, delivery) if may_follow else {}
        gate.rejected_before = rejected_keys(tx, delivery.id)
        may_leave_out = bool(blocks.taken_out or gate.rejected_before) or may_follow
        is_judged = not is_approved and (gate.needs_whole(tx) or judges_pieces(found.policy) or may_leave_out)
    if is_approved:
        approved = Approved(blocks)
        return "held" if delivery.content != "kept" and approved.waits_again(on_held) else approved
    if not is_judged:
        return None
    if gate.is_whole_needed and gate.waits_whole(on_held):
        return "held"
    # Judged whole, each block is sent through the gate, which tells one shaped otherwise since (adversarial review).
    sends_through = judges_pieces(found.policy) or may_leave_out or gate.is_whole_needed
    return gate if sends_through or gate.verdict.mass_delete is not None else None


class Gate:
    """One attempt of a delivery through its route's approval gate; made by `judged`."""

    def __init__(self, blocks: AttemptBlocks) -> None:
        self._blocks = blocks
        self._route = blocks.route
        self._delivery = blocks.delivery
        self._policy: Policy = blocks.route.policy
        self._holdings: SliceHoldings | None = None
        self.waiting_groups: dict[str, int] = {}  # the slice's groups that wait, each with the commit it waits from
        self.rejected_before: set[str] = set()  # the keys of what was rejected, which the delivery sends again
        self.is_whole_needed = False
        self.verdict = Verdict()
        self._judged_as: dict[int, str] = {}  # each block's shaped digest, as judging the whole delivery saw it

    # The whole delivery, before its first write.

    def needs_whole(self, tx: Transaction) -> bool:
        """Whether the delivery has to be judged whole, told from what it could delete at most."""
        at_most: int | None = 0
        if can_be_mass_delete(self._policy, MOST_RECORDS):
            at_most = self._what_is_there(tx).held.count if self._blocks.replaces_slice else self._most_deletes(tx)
        self.is_whole_needed = needs_whole(self._policy, at_most, replaces_slices=self._blocks.replaces_slice)
        return self.is_whole_needed

    def _most_deletes(self, tx: Transaction) -> int:
        """The most records the delivery could delete: its deletes, and with transforms every record of it."""
        return sending.count_changes(tx, self._blocks.attempt, deletes_only=not self._route.has_transforms)

    def _what_is_there(self, tx: Transaction) -> SliceHoldings:
        """What the destination has of the slice, read once per attempt."""
        if self._holdings is None:
            read = holdings.replaced if self._blocks.replaces_slice else holdings.referenced
            self._holdings = read(tx, self._delivery)
        return self._holdings

    def waits_whole(self, on_held: Callable[[Transaction], None]) -> bool:
        """Judges the whole delivery, unless an earlier attempt did under the same policy; holds it when it waits as one."""
        with self._blocks.store.transaction(self._blocks.context) as tx:
            earlier = verdicts.kept_verdict(tx, self._delivery.id)
        if earlier is not None and earlier.policy == self._policy.fingerprint:
            self.verdict = earlier.verdict
            self._judged_as = dict(earlier.shaped)
            return False
        counted = self.count()
        if counted.verdict.is_whole:
            self._hold_whole(counted, on_held)
            return True
        self.verdict = counted.verdict
        with self._blocks.store.transaction(self._blocks.context) as tx:
            sending.renew(tx, self._blocks.attempt)
            kept_verdict = KeptVerdict(counted.verdict, self._policy.fingerprint, self._judged_as)
            verdicts.keep_verdict(tx, self._delivery.id, kept_verdict)
            verdicts.add_matched(tx, self._delivery.id, self._matched_by_removal(counted))
        return False

    def count(self) -> _Counted:
        """Shapes the whole delivery, writing nothing, and decides what waits of it as a whole.

        A replacement is compared with what its slice had, so the blocks an earlier attempt sent count too.
        """
        tally = Tally(self._policy, replaces_slices=self._blocks.replaces_slice)
        for number in self._blocks.numbers(done_too=self._blocks.replaces_slice):
            looked = self._look_at(BlockToSend(number, maybe_sent=False), for_whole=True)
            self._judged_as[number] = shaped_digest(looked.shaped)
            for piece in looked.shaped.pieces:
                tally.add(key_of(piece.change_id), _as_piece(piece, looked.shaped, looked.known))
        with self._blocks.store.transaction(self._blocks.context) as tx:
            there = self._what_is_there(tx)
        removed = [each for key in sorted(tally.removed(there.held)) for each in there.pieces[key]]
        return _Counted(tally.verdict(there.held), removed)

    @staticmethod
    def _matched_by_removal(counted: _Counted) -> Counter[str]:
        """How many records a mass delete removes by replacing the slice, which no piece says."""
        removed = {key_of(each) for each in counted.removed}
        return Counter({MASS_DELETE: len(removed)} if counted.verdict.mass_delete is not None and removed else {})

    def _hold_whole(self, counted: _Counted, on_held: Callable[[Transaction], None]) -> None:
        """Keeps every change of the delivery still to send and holds it, for every delivery's reason when its policy gives none."""
        verdict = replace(counted.verdict, is_whole=True, why=counted.verdict.why or EVERY_DELIVERY)
        matched = self._matched_by_removal(counted)
        unkept: list[Answer] = []
        blocks: list[NewKeptBlock] = []
        numbers = self._blocks.numbers()
        for number in numbers:
            looked = self._look_at(BlockToSend(number, maybe_sent=False))
            self._as_judged(number, looked.shaped)
            changes = self._kept_of(looked, verdict, matched, unkept)
            blocks.append(NewKeptBlock.of(number, changes))
        blocks += self._removals(counted, verdict, max(numbers, default=-1) + 1)
        with self._blocks.store.transaction(self._blocks.context) as tx:
            recording.set_aside_unsent(tx, self._blocks.attempt, unkept)
            holding.hold_whole(
                tx,
                self._blocks.attempt,
                blocks,
                KeptVerdict(verdict, self._policy.fingerprint, self._judged_as),
                matched,
            )
            on_held(tx)
        count = sum(block.row_count for block in blocks)
        LOG.info("%s waits whole, %d change(s): %s", self._blocks.named(), count, verdict.why)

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

    def _removals(self, counted: _Counted, verdict: Verdict, first: int) -> list[NewKeptBlock]:
        """The records the slice's replacement leaves out, in blocks of their own from number `first`: shown, never sent."""
        size = self._blocks.attempt.block_size
        why = verdict.mass_delete
        rule = None if why is None else MASS_DELETE
        with self._blocks.store.transaction(self._blocks.context) as tx:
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
        """Sends one block: what waits of it is committed first, then the rest is written and answered."""
        looked = self._look_at(block)
        self._as_judged(block.number, looked.shaped)
        read = looked.read
        pieces = self._judge_all(looked, self.verdict)
        # A slice's replacement goes whole or waits whole, and this one goes.
        holds = not self._blocks.replaces_slice
        waits = [each for each in pieces if holds and each.said.waits]
        going = [each for each in pieces if not (holds and each.said.waits)]
        held, secret = self._apart(waits)
        held = self._with_what_is_there(read, held)
        said = Counter(rule for each in going for rule in each.said.matched)
        answers = [self._unkept(read, each) for each in secret]
        answers += [outgoing.undeleted_answer(change) for change in _of_keys(read.changes, looked.shaped.undeleted)]
        to_hold = [self._to_hold(read, each) for each in held]
        self._blocks.write(read, block, tuple(each.piece for each in going), to_hold, answers, said)

    def _as_judged(self, number: int, shaped: ShapedBlock) -> None:
        """Raises `ShapedOtherwiseError` when block `number` is shaped otherwise than when the delivery was judged whole."""
        judged_as = self._judged_as.get(number)
        if judged_as is not None and judged_as != shaped_digest(shaped):
            raise ShapedOtherwiseError(
                f"block {number}: the route's transforms answered otherwise when sending than when judging"
                " the whole delivery, so it is not sent. A transform must give the same answer for the same"
                " record: read what it depends on from the record, then retry the delivery"
            )

    def _look_at(self, block: BlockToSend, *, for_whole: bool = False) -> _Looked:
        """The block read and shaped, with what the destination has of its pieces where judging needs it.

        `for_whole` is judging the whole delivery, which reads the destination only where its verdict
        needs it: what holds only its change is judged again block by block as it is sent. What follows
        a waiting group is taken out, as it is only now that a piece's group is told.
        """
        read = self._blocks.read(block)
        shaped = self._shape(read)
        compares = needs_current(self._policy)
        if for_whole:
            compares = whole_needs_current(self._policy, replaces_slices=self._blocks.replaces_slice)
        is_compared = compares or bool(self.waiting_groups)
        looked = _Looked(read, shaped, self._look_up(read.block, shaped.pieces) if is_compared else {})
        # Shaped again, a record may fall into a waiting group too: again until none does (Codex's review).
        while self.waiting_groups and (left := self._without_followers(looked)) is not looked:
            looked = left
        return looked

    def _without_followers(self, looked: _Looked) -> _Looked:
        """The block without the records that follow a waiting group: each is taken out whole, to be shaped again later.

        The rest is shaped again without them, so the block is judged as it is sent: a table transform sees the
        same records both times (#202 item 14).
        """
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
        with self._blocks.store.transaction(self._blocks.context) as tx:
            behind.take_out_followers(tx, self._blocks.attempt, read.changes, groups)
        going = [change for change in read.changes if change.key not in groups]
        block = replace(
            read.block, changes=tuple(each for each in read.block.changes if key_of(each.change_id) not in groups)
        )
        left = replace(read, changes=going, block=block)
        reshaped = self._shape(left)
        return _Looked(left, reshaped, self._look_up(block, reshaped.pieces))

    def _shape(self, read: ReadBlock) -> ShapedBlock:
        """What the route's transforms make of the block."""
        if not read.block.changes:
            return ShapedBlock(())
        with self._blocks.kept_alive():
            return self._blocks.host.shape(read.block, asks(self._policy))

    def _look_up(self, block: ChangeBlock, pieces: Sequence[Change]) -> dict[str, _Known]:
        """What the destination has of each piece: asked of it, else what the route last sent it."""
        if not pieces:
            return {}
        with self._blocks.kept_alive():
            asked = self._blocks.host.current(replace(block, changes=tuple(pieces)))
        return self._with_last_sent(pieces, asked or {})

    def _with_last_sent(self, pieces: Sequence[Change], asked: Mapping[str, Record | None]) -> dict[str, _Known]:
        """What the destination said of each piece, and for those it did not, what the route last sent."""
        known = {each: _Known(record, "destination") for each, record in asked.items()}
        left = [piece.change_id for piece in pieces if piece.change_id not in known]
        if left:
            with self._blocks.store.transaction(self._blocks.context) as tx:
                sent = last_sent(tx, self._route.id, left)
            known |= {each: _Known(record, "last sent") for each, record in sent.items()}
        return known

    def _judge_all(self, looked: _Looked, verdict: Verdict) -> list[_JudgedPiece]:
        """What the policy says of each piece no earlier attempt took out, compared with what the destination has."""
        return [
            _JudgedPiece(
                piece,
                self._said_of(looked, piece, verdict),
                looked.known.get(piece.change_id, _NOT_KNOWN),
            )
            for piece in looked.shaped.pieces
            if piece.change_id not in self._blocks.taken_out
        ]

    def _said_of(self, looked: _Looked, piece: Change, verdict: Verdict) -> Judged:
        """What the policy says of the piece; one of a record rejected before waits whatever it says, for that reason."""
        judged_as = _as_piece(piece, looked.shaped, looked.known)
        said = judge(self._policy, verdict, judged_as, clears_absent=self._blocks.replaces_slice)
        if key_of(piece.change_id) not in self.rejected_before:
            return said
        return replace(said, waits=True, line=REJECTED_BEFORE, why=REJECTED_BEFORE)

    def _with_what_is_there(self, read: ReadBlock, held: list[_JudgedPiece]) -> list[_JudgedPiece]:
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
        if secret and self._blocks.replaces_slice:
            raise CannotKeepError(f"{len(secret)} record(s) of the slice can't wait: {HOLDS_A_SECRET}")
        return can_be_kept, secret

    def _holds_a_secret(self, piece: Change) -> bool:
        """Whether masking would change the piece."""
        mask = self._blocks.host.mask
        return mask.text(piece.key) != piece.key or mask.value(piece.record) != piece.record

    def _masked(self, record: Record | None) -> Record | None:
        """The record with the connection's secrets masked."""
        return cast(Record | None, self._blocks.host.mask.value(record))

    def _to_hold(self, read: ReadBlock, held: _JudgedPiece) -> ToHold:
        """The piece as it is held, with where its record first came from."""
        [source] = _of_keys(read.changes, [key_of(held.piece.change_id)])
        return ToHold(self._kept(read, held), held.said.group, held.said.matched, origin_of(source))

    def _kept(self, read: ReadBlock, held: _JudgedPiece) -> KeptChange:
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
            cross_referenced=held.piece.change_id in held.piece.dest_ids,
            rule=held.said.rule,
            line=held.said.line,
            why=None if why is None else self._blocks.host.mask.text(why),
        )

    def _unkept(self, read: ReadBlock, held: _JudgedPiece) -> Answer:
        """The answer that sets a piece holding a secret aside, its record masked."""
        [source] = _of_keys(read.changes, [key_of(held.piece.change_id)])
        given = Answer.to(source, "refused", reason=HOLDS_A_SECRET)
        masked = self._masked(held.piece.record)
        return replace(given, change_id=held.piece.change_id, op=held.piece.op, payload=masked)


def _as_piece(piece: Change, shaped: ShapedBlock, known: Mapping[str, _Known]) -> Piece:
    """The piece as the policy judges it."""
    current = known.get(piece.change_id, _NOT_KNOWN).as_current
    return Piece(piece.op, piece.record, current, shaped.preconditions.get(piece.change_id, frozenset()))


def _of_keys(changes: Sequence[sending.Change], keys: Sequence[str]) -> list[sending.Change]:
    """The source changes of these keys."""
    by_key = {change.key: change for change in changes}
    return [by_key[key] for key in keys]


def _kept_as(source: sending.Change, delivery: Delivery) -> KeptChange:
    """The source change as it would be kept: the record it came from is its version's, where it says so."""
    version_id = delivery.version_id if source.origin is None else source.origin.version_id
    where = (source.commit_number, source.block_number, source.row_index, version_id)
    return KeptChange(change_id(source.key), source.key, source.op, source.key, source.fields, *where)


def shaped_digest(shaped: ShapedBlock) -> str:
    """What a block's transforms made of the pieces that go, as one hash: each piece, its key and its preconditions.

    Only the pieces that remain count: a record taken out of the block afterwards, following a waiting
    group, is shaped when judging and not when sending (adversarial review, round 5).
    """
    pieces = [
        [each.change_id, each.op, each.key, each.record, sorted(shaped.preconditions.get(each.change_id, ()))]
        for each in shaped.pieces
    ]
    return hashlib.sha256(canonical_json(pieces).encode()).hexdigest()
