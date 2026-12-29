"""One attempt's blocks as an approval gate sends them: read, written and recorded, with what waits committed first (approval-gate).

`gate` judges what goes, `approved` sends what an approver let go; both go through here, so in both a
change that waits is committed before anything of its block is written, and the attempt's lease is
kept while its package works (design decision 7). Its log, `fcon.approvals`, has counts and rules'
names, never a key or a value.
"""

import logging
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from uuid import UUID

from fcon_sdk.changes import Change, ChangeBlock, Outcomes
from fcon_sdk.core.gate_policy import BY_SLICE
from fcon_server.delivery import behind, holding, outgoing, parents, recording, sending, verdicts
from fcon_server.delivery.gate_host import GateHost, Written
from fcon_server.delivery.holding import ToHold
from fcon_server.delivery.ledger import Delivery
from fcon_server.delivery.order import Started
from fcon_server.delivery.recording import Answer
from fcon_server.delivery.routes import Route
from fcon_server.delivery.sending import BlockOfChanges, BlockToSend
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

LOG = logging.getLogger("fcon.approvals")


@dataclass(frozen=True)
class ReadBlock:
    """A block of the delivery as it is stored: its changes, those that go once children without a parent are out, and as sent."""

    of: BlockOfChanges
    changes: list[sending.Change]
    block: ChangeBlock

    @property
    def is_whole(self) -> bool:
        """Whether nothing was left out of it, so a block left with no piece says its slice is empty."""
        return not self.of.replaced and len(self.changes) == len(self.of.changes)


def origin_of(source: sending.Change) -> UUID | None:
    """The delivery the source change's record first came in, when it was released into this one."""
    return None if source.origin is None else source.origin.delivery_id


class AttemptBlocks:
    """The blocks of a delivery's running attempt: `read` one, `write` what goes of it."""

    def __init__(  # noqa: PLR0913  # the attempt, how its package is reached, and what the ledger says of both
        self, store: Store, context: Context, attempt: Started, host: GateHost, found: Route, delivery: Delivery
    ) -> None:
        self.store = store
        self.context = context
        self.attempt = attempt
        self.host = host
        self.route = found
        self.delivery = delivery
        self.taken_out: set[str] = set()  # the change ids an earlier attempt took out to wait for approval

    @property
    def replaces_slice(self) -> bool:
        """Whether the delivery replaces its slice: its route's way, and it holds the slice's state.

        A released delivery holds only some records, so it replaces nothing, on any route (adversarial
        review, round 5).
        """
        return self.route.replaces_slices and self.delivery.content == "state"

    def numbers(self, *, done_too: bool = False) -> list[int]:
        """The numbers of the delivery's blocks still to send, or of every one."""
        with self.store.transaction(self.context) as tx:
            if done_too:
                return list(range(sending.block_count(tx, self.attempt)))
            return [block.number for block in sending.blocks_to_send(tx, self.attempt)]

    def kept_alive(self) -> sending.KeptAlive:
        """Keeps the attempt's lease while the host works."""
        return sending.KeptAlive(self.store, self.context, self.attempt)

    def read(self, block: BlockToSend) -> ReadBlock:
        """The block as it is stored, its lease renewed; children whose parent is not there wait, as without a gate.

        So does what follows a waiting change of its record. What an approver let go is sent whole:
        its parents are there, or it would not have been judged.
        """
        with self.store.transaction(self.context) as tx:
            sending.renew(tx, self.attempt)
            of = sending.block_changes(tx, self.attempt, block.number)
            changes = of.changes
            if not of.is_ready:
                changes = parents.split_children(tx, self.attempt, changes)
                changes = behind.split_followers(tx, self.attempt, changes)
            to_send = outgoing.change_block(tx, self.delivery, block.number, block.maybe_sent, changes)
        return ReadBlock(of, changes, to_send)

    def write(  # noqa: PLR0913  # the block, what goes of it, what waits, and what is only recorded
        self,
        read: ReadBlock,
        block: BlockToSend,
        going: tuple[Change, ...],
        to_hold: Sequence[ToHold],
        answers: Sequence[Answer],
        matched: Counter[str] | None = None,
    ) -> None:
        """Commits what waits, has the rest written, and records every answer."""
        says_the_whole = read.block.kind in {"complete", "starting"}  # a slice's state, or a route's starting one
        clears_slice = self.replaces_slice and says_the_whole and read.is_whole
        is_written = bool(going) or clears_slice
        with self.store.transaction(self.context) as tx:
            if is_written:
                sending.mark_block_started(tx, self.attempt, block.number)
            per_group = self.route.policy.mode == "by-group" and self.route.policy.group != BY_SLICE
            holding.take_out(tx, self.attempt, block.number, to_hold, per_group=per_group)
        written = Written((), Outcomes())
        if is_written:
            with self.kept_alive():
                written = self.host.write(replace(read.block, changes=going))
        given = [*outgoing.answers(read.changes, written.pieces, written.outcomes), *answers]
        with self.store.transaction(self.context) as tx:
            mask = self.host.mask.text
            replaced = read.of.replaced
            held = {each.change.key for each in to_hold}
            sent = [change for change in read.changes if change.key not in held]
            if recording.block_done(
                tx, self.attempt, block.number, given, replaced_before=replaced, mask=mask, sent=sent
            ):
                verdicts.add_matched(tx, self.delivery.id, matched or Counter())
        if to_hold or not read.of.is_ready:
            self._log_block(block.number, len(going), to_hold)

    def _log_block(self, number: int, going: int, held: Sequence[ToHold]) -> None:
        """Logs how many of a judged block's changes go and wait, by rule."""
        by_rule = Counter(each.change.rule or "no rule" for each in held)
        rules = ", ".join(f"{rule} {count}" for rule, count in sorted(by_rule.items()))
        waiting = f"{len(held)} wait ({rules})" if held else "none waits"
        LOG.info("%s, block %d: %d change(s) go, %s", self.named(), number, going, waiting)

    def named(self) -> str:
        """The delivery as a log line names it, with its tenant."""
        return f"tenant {self.context.tenant_id}: delivery {self.delivery.id}"
