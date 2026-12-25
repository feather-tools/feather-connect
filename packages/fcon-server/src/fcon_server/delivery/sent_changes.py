"""What a delivery sent, change by change, as a hold shows what would be (dashboard-pages, #188; spec: approvals).

Each change that was sent is put beside its source's record, as of the delivery's commit, and what
the destination had just before (`sent_before`). A route that replaces whole slices sends nothing of a
record it leaves out, though its slice loses it, so what the replacement removed is told beside them, as
the hold of such a delivery tells it. What a route sends is made by its transforms, which
may have renamed a personal field, so for one who may not see personal data only the key, what was
done and the outcome are given: no payload is taken from the answers for them.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from uuid import UUID

from fcon_sdk.changes import Op, Record
from fcon_sdk.core.gate import NoRecord
from fcon_server.data.blocks import decode_column
from fcon_server.delivery.kept import KeptChange
from fcon_server.delivery.last_sent import TAKEN, known_record
from fcon_server.delivery.recording import Outcome
from fcon_server.delivery.seen import Missing, SeenChange, hidden, seen
from fcon_server.delivery.sent_before import MOST_BLOCKS, Held, SentAt, records_before, slice_before
from fcon_server.delivery.sources import SliceOf, review_of, sources_of
from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class KeptAnswer:
    """A row of a delivery's answers: the change, what was answered, and when. `payload` is None when it was not asked for."""

    change_id: str
    key: str
    sent_key: str | None
    op: Op
    outcome: Outcome
    destination_id: str | None
    reason: str | None
    at: datetime
    payload: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class _Of:
    """What the delivery is of: its route, its slice and its commit, whether its route replaces slices, and when it did.

    `replaced_at` is when a delivery of a slice's whole state was applied; None for another, or one not applied.
    """

    route_id: UUID
    dataset_id: UUID
    partition_id: UUID
    commit_number: int
    replaces_slices: bool
    replaced_at: datetime | None


_OF = """
    SELECT d.route_id, d.dataset_id, d.partition_id, d.commit_number,
        coalesce(c.definition ->> 'write_mode' = 'replace_slice', false) AS replaces_slices,
        CASE WHEN d.content = 'state' THEN d.applied_at END AS replaced_at
    FROM fcon.delivery d
    JOIN fcon.catalog_entry e ON e.tenant_id = %(tenant_id)s AND e.id = d.route_id
    LEFT JOIN fcon.catalog_definition c ON c.tenant_id = %(tenant_id)s
        AND c.package_version_id = e.package_version_id AND c.entry_id = e.id
    WHERE d.tenant_id = %(tenant_id)s AND d.id = %(id)s
"""


LEFT_OUT_SHOWN = 25  # records a replacement removed that a page shows; a look for a key finds any


@dataclass(frozen=True)
class LeftOut:
    """What a slice's replacement removed by leaving it out: the first `LEFT_OUT_SHOWN`, as deletes, and of how many records.

    A record a transform split was several there, so `changes` may be more than `count`; `are_all` says that none
    is left out of them. `count` is None when it is not known: what the slice had, or what was sent, is no longer
    all kept, or is too much to read for a page.
    """

    changes: tuple[SeenChange, ...] = ()
    count: int | None = None
    are_all: bool = True


@dataclass(frozen=True)
class Sent:
    """What a delivery sent of the answers asked for, and what its replacement left out; None when there is nothing to say."""

    changes: tuple[SeenChange, ...] = ()
    left_out: LeftOut | None = None


@dataclass(frozen=True)
class Wanted:
    """What a page asks of what was sent: of one record's key, or of any; with what was left out; and what it may show."""

    key: str | None
    with_left_out: bool
    may_see: bool


def sent_by(tx: Transaction, delivery_id: UUID, answers: Sequence[KeptAnswer], wanted: Wanted) -> Sent:
    """The changes these answers of the delivery are of, in their order; one the destination skips was never sent.

    What a slice's replacement left out comes beside them when it is wanted. Without the right to see
    personal data (`wanted.may_see`) no value is given.
    """
    of = tx.fetch_one(_Of, _OF, {"id": delivery_id})
    sent = [each for each in answers if each.outcome != "skipped"]
    if of is None:  # pragma: no cover - the caller read the delivery in this transaction
        return Sent()
    was = _slice_was(tx, of, sent)
    changes = _changes(tx, delivery_id, of, sent, was, may_see=wanted.may_see) if sent else ()
    is_told = wanted.with_left_out and of.replaces_slices and of.replaced_at is not None
    return Sent(changes, _left_out(tx, delivery_id, of, was, wanted) if is_told else None)


type _Slice = dict[str, Held] | None


def _slice_was(tx: Transaction, of: _Of, sent: Sequence[KeptAnswer]) -> _Slice:
    """What the slice had before the delivery, on a route that replaces slices; None when not known, or not such a route."""
    at = of.replaced_at or min((each.at for each in sent), default=None)
    if at is None or not of.replaces_slices:
        return None
    return slice_before(tx, of.route_id, of.partition_id, at)


def _changes(  # noqa: PLR0913  # the delivery, its answers and what was there are beside what may be shown
    tx: Transaction, delivery_id: UUID, of: _Of, sent: Sequence[KeptAnswer], was: _Slice, *, may_see: bool
) -> tuple[SeenChange, ...]:
    """The changes sent, each beside its source's record and what was there."""
    before = _before(tx, delivery_id, of, sent, was)
    changes = [_kept(each, of, before[each.change_id], may_see=may_see) for each in sent]
    if may_see:
        review = review_of(tx, of.route_id)
        sources = sources_of(tx, SliceOf(of.dataset_id, of.partition_id), changes)
        shown = [seen(change, source, review, 0) for change, source in zip(changes, sources, strict=True)]
    else:
        shown = [hidden(change, 0) for change in changes]
    return tuple(replace(line, why=_not_taken(each)) for line, each in zip(shown, sent, strict=True))


def _before(
    tx: Transaction, delivery_id: UUID, of: _Of, sent: Sequence[KeptAnswer], was: _Slice
) -> dict[str, Record | NoRecord]:
    """What the destination had of each change's record before the delivery."""
    if not of.replaces_slices:
        places = {each.change_id: SentAt(delivery_id, of.partition_id, each.at) for each in sent}
        return records_before(tx, of.route_id, places)
    if was is None:
        return {each.change_id: NoRecord.NOT_KNOWN for each in sent}
    return {
        each.change_id: was[each.change_id].record if each.change_id in was else NoRecord.NOT_THERE for each in sent
    }


def _left_out(tx: Transaction, delivery_id: UUID, of: _Of, was: _Slice, wanted: Wanted) -> LeftOut | None:
    """The records the slice had that the delivery did not send; None when it left none out."""
    sent = None if was is None else _change_ids(tx, delivery_id)
    if was is None or sent is None:
        return LeftOut()
    gone = [(change_id, held) for change_id, held in was.items() if change_id not in sent]
    if wanted.key is not None:
        gone = [each for each in gone if each[1].key == wanted.key]
    if not gone:
        return None
    first = sorted(gone, key=lambda each: (each[1].key, each[0]))[:LEFT_OUT_SHOWN]
    changes = [_removed(change_id, held, of, may_see=wanted.may_see) for change_id, held in first]
    count, are_all = len({held.key for _, held in gone}), len(first) == len(gone)
    if wanted.may_see:
        review = review_of(tx, of.route_id)
        return LeftOut(tuple(seen(each, Missing.NOT_THERE, review, 0) for each in changes), count, are_all)
    return LeftOut(tuple(hidden(each, 0) for each in changes), count, are_all)


@dataclass(frozen=True)
class _Kept:
    """How many blocks a delivery sent, and for how many the answers are still kept."""

    blocks: int
    answered: int


_KEPT = """
    SELECT (SELECT count(*) FROM fcon.delivery_block b
            WHERE b.tenant_id = %(tenant_id)s AND b.delivery_id = %(id)s) AS blocks,
        (SELECT count(DISTINCT a.block_number) FROM fcon.delivery_answer a
            WHERE a.tenant_id = %(tenant_id)s AND a.delivery_id = %(id)s) AS answered
"""


@dataclass(frozen=True)
class _Data:
    """A block of answers' bytes."""

    data: bytes


_ANSWERS = "SELECT id FROM fcon.delivery_answer WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s"
_ANSWER = "SELECT data FROM fcon.delivery_answer WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


@dataclass(frozen=True)
class _Block:
    """A block of answers, without its bytes."""

    id: UUID


def _change_ids(tx: Transaction, delivery_id: UUID) -> set[object] | None:
    """The ids of all the delivery sent; None when its answers are no longer all kept, or are more than a look reads."""
    kept = tx.fetch_one(_Kept, _KEPT, {"id": delivery_id})
    if kept is None or kept.answered < kept.blocks or kept.blocks > MOST_BLOCKS:
        return None
    found: set[object] = set()
    for block in tx.fetch_all(_Block, _ANSWERS, {"id": delivery_id}):
        for stored in tx.fetch_all(_Data, _ANSWER, {"id": block.id}):
            found.update(decode_column(stored.data, "change_id"))
    return found


def _removed(change_id: str, held: Held, of: _Of, *, may_see: bool) -> KeptChange:
    """A record left out, as the gate keeps one its slice's replacement removes; without its values when they may not be seen."""
    current = held.record if may_see else dict[str, object]()
    place = (of.commit_number, 0, 0)
    return KeptChange(
        change_id, held.key, "delete", held.key, None, *place, current=current, known_from="last sent", role="removed"
    )


def _kept(answer: KeptAnswer, of: _Of, before: Record | NoRecord, *, may_see: bool) -> KeptChange:
    """The change as the gate keeps one, so that it is shown the same; without its values when they may not be seen."""
    is_known = before is not NoRecord.NOT_KNOWN
    current = None if isinstance(before, NoRecord) else before if may_see else dict[str, object]()
    return KeptChange(
        answer.change_id,
        answer.key,
        answer.op,
        answer.sent_key or answer.key,
        None if answer.op == "delete" or answer.payload is None else known_record(answer.payload),
        of.commit_number,
        0,
        0,
        current=current,
        known_from="last sent" if is_known else "not known",
    )


def _not_taken(answer: KeptAnswer) -> str | None:
    """Why the destination did not take the change; None when it did."""
    if answer.outcome in TAKEN:
        return None
    return answer.outcome if answer.reason is None else f"{answer.outcome}: {answer.reason}"
