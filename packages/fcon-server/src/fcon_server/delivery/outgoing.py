"""A block as a destination gets it, and its answers as the ledger records them: what every sender shares.

The deliver task on a worker and `fcon data deliver` both send a delivery's blocks. `change_block`
makes the SDK's `ChangeBlock` of a block's changes: its key, its slice, its kind, and each change
with its idempotency key and the destination's ids of the key's pieces the route holds.
`answers` turns the destination's outcome for each piece the route's transforms made into the
ledger's `Answer`, with the piece's key and record as sent; `undeleted_answer` is the one to a
delete the destination skips, so the ledger says it (#146).
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from fcon_sdk.boundary.delivering import SentPiece
from fcon_sdk.changes import BlockKind, Change, ChangeBlock, Outcomes
from fcon_sdk.core.keys import block_key, change_id, idem_key, key_of
from fcon_sdk.values import Partition
from fcon_server.delivery import sending
from fcon_server.delivery.ledger import Delivery
from fcon_server.delivery.recording import Answer
from fcon_server.delivery.routes import route
from fcon_server.store.transaction import Transaction

DELETES_SKIPPED = "the destination skips deletes"  # as the in-memory engine says it


@dataclass(frozen=True)
class _Partition:
    """A slice's values and bounds."""

    values: dict[str, object]
    starts_at: datetime | None
    ends_at: datetime | None


_PARTITION = """
    SELECT "values", starts_at, ends_at FROM fcon.partition WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""


def block_kind(delivery: Delivery) -> BlockKind:
    """What the destination is told the block is: a route's starting state, a slice's whole state, or changes."""
    if delivery.kind == "starting":
        return "starting"
    return "complete" if delivery.content == "state" else "changes"


def _partition_of(tx: Transaction, delivery: Delivery) -> Partition:
    """The delivery's slice, as a destination gets it."""
    found = tx.fetch_one(_Partition, _PARTITION, {"id": delivery.partition_id})
    if found is None:  # pragma: no cover - a delivery's slice is kept while the delivery is
        raise LookupError(delivery.partition_id)
    return Partition(found.values, found.starts_at, found.ends_at)  # type: ignore[arg-type]


def _record_of(change: sending.Change) -> dict[str, object] | None:
    """What a change carries: an upsert its fields, a delete the key's last stored content, a piece's delete none."""
    if change.op == "delete" and not change.fields:
        return None
    return change.fields


def change_block(
    tx: Transaction, delivery: Delivery, number: int, maybe_sent: bool, changes: list[sending.Change]
) -> ChangeBlock:
    """The block of source changes as the route's transforms get it: its key, its slice, each change with its keys and known ids."""
    key = block_key(str(delivery.id), number)
    known = {each: sending.stored_pieces(tx, delivery.route_id, each) for each in {change.key for change in changes}}
    sent = tuple(
        Change(
            change.change_id,
            change.op,
            change.sent_key or change.key,
            _record_of(change),
            idem_key(key, change.change_id),
            known[change.key],
            maybe_sent,
        )
        for change in changes
    )
    return ChangeBlock(str(delivery.id), number, _partition_of(tx, delivery), block_kind(delivery), key, sent)


def clears_slice(tx: Transaction, delivery: Delivery, of: sending.BlockOfChanges) -> bool:
    """Whether the block, with no change in it, says its slice has no records, so the destination removes what it has of it.

    Only on a route that replaces slices, and never for a block whose changes were left out as older.
    """
    if of.changes or of.replaced or block_kind(delivery) not in {"complete", "starting"}:
        return False
    return route(tx, delivery.route_id).replaces_slices


def answers(changes: Sequence[sending.Change], pieces: Sequence[SentPiece], outcomes: Outcomes) -> list[Answer]:
    """The answer to each piece sent, as the destination gave it, where its source change's record is.

    A piece's source change is the one of its change id's key (the supervisor checked the block
    holds it); the answer keeps that key, for the cross-reference, and the key and record sent. A
    piece an approver let go is a change of its own, kept with its own place.
    """
    by_key = {change.key: change for change in changes}
    by_change_id = {change.change_id: change for change in changes}
    found: list[Answer] = []
    for piece in pieces:
        source = by_change_id.get(piece.change_id) or by_key[key_of(piece.change_id)]
        outcome = outcomes[piece.change_id]
        where = (source.block_number, source.row_index, source.commit_number, source.origin)
        found.append(
            Answer(
                piece.change_id,
                source.key,
                piece.op,
                piece.record,
                outcome.status,
                outcome.dest_id,
                outcome.reason,
                *where,
                sent_key=piece.key,
            )
        )
    return found


def undeleted_answer(source: sending.Change) -> Answer:
    """The answer to the delete of a record at a destination that skips deletes: nothing was sent, as the ledger then says."""
    skipped = Answer.to(replace(source, op="delete"), "skipped", reason=DELETES_SKIPPED)
    return replace(skipped, change_id=change_id(source.key), payload=None)


def nothing_to_delete_answers(
    tx: Transaction, delivery: Delivery, changes: Sequence[sending.Change], answers: Sequence[Answer]
) -> list[Answer]:
    """The answers to the source deletes no piece was sent for, of keys the route holds no piece of: already current.

    The destination has nothing of the record, so nothing was sent; the answer still notes the
    delete's commit for its key, so a retry of an older delivery finds the route holds it newer and
    leaves its copy out (convention 20; #207 round 6).
    """
    answered = {answer.key for answer in answers}
    return [
        replace(Answer.to(change, "already_current"), payload=None)
        for change in changes
        if change.op == "delete"
        and change.key not in answered
        and not sending.stored_pieces(tx, delivery.route_id, change.key)
    ]


def undeleted_answers(changes: Sequence[sending.Change], keys: Sequence[str]) -> list[Answer]:
    """The answers to the deletes of these source keys, which the destination skips."""
    by_key = {change.key: change for change in changes}
    return [undeleted_answer(by_key[key]) for key in keys]
