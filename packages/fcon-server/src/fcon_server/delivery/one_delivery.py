"""One delivery as its page shows it: where it went, its counts, its attempts, what the destination answered (#174).

For an operator or above (`SEE_DELIVERIES`). An answer is a record's key, its outcome, the
destination's id of it and its reason, cleaned of secrets as it was written, with what was sent as
`sent_changes` shows it. Its values, a personal part of its slice's name, and an id that is or may be a
key a transform made are only for one who may see personal data. The answers are read a kept block at a
time, `ANSWERS_PAGE` to a page and at most `BLOCKS_READ` blocks to a look, so one for a key stops and
says where to go on (dashboard-pages, Threats).
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, LiteralString, cast
from uuid import UUID

from fcon_sdk.core.order import DONE_FOR_ORDERING
from fcon_server.catalog.known_settings import Kind, setting_named
from fcon_server.data.blocks import read_columns
from fcon_server.data.masking import destination_id, slice_names
from fcon_server.delivery.listing import OPEN_NOW, Counts
from fcon_server.delivery.operating import has_open_task, is_stuck_reverse
from fcon_server.delivery.retrying import RETRYING, RETRYING_COLUMNS, Retrying, RetryingFacts, retrying
from fcon_server.delivery.routes import RouteNotInCodeError, dataset_of, route
from fcon_server.delivery.seen import SeenChange
from fcon_server.delivery.sent_changes import KeptAnswer, LeftOut, Wanted, sent_by
from fcon_server.store.errors import NotFoundError
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Action, Caller, require

ANSWERS_PAGE = 25  # answers a page shows
BLOCKS_READ = 20  # blocks of answers one look reads


@dataclass(frozen=True)
class Attempt:
    """A try at the delivery: its number, when it ran, its state, and the error it ended with."""

    number: int
    state: str
    started_at: datetime
    ended_at: datetime | None
    error_kind: str | None
    error: str | None


@dataclass(frozen=True)
class Other:
    """Another delivery this one names: its id, and its version's number when it has one."""

    id: UUID
    version: int | None


@dataclass(frozen=True)
class Later:
    """A later delivery of the slice that holds all of it, so it may supersede a failed one: its id, version and state."""

    id: UUID
    version: int | None
    state: str


@dataclass(frozen=True)
class LastTask:
    """The newest task of a delivery that failed: failed too, which a retry requeues, or one that will try it again."""

    id: UUID
    state: str
    row_version: int


@dataclass(frozen=True)
class WaitingHolds:
    """The holds of a delivery that wait to be decided: how many, and the oldest."""

    count: int
    first: UUID | None


type Decision = Literal["approved", "rejected"]


@dataclass(frozen=True)
class ShownDelivery:
    """A delivery: its route, dataset and slice, its version, state and why, its counts, its attempts, and those it names.

    `waits_behind` is the one it waits behind; `last_task` the task of a failed one, None for any other.
    `decision` is what an approver decided of all it sends, None for one nobody was asked about; `holds`
    is None for a caller who may not decide holds, as when none waits. `row_version` is what a move
    names; `retrying` says how far a delivery being tried again has got; `later` are the deliveries
    that may supersede a failed one; `caught_up_by` is the catch-up a skip of it made.
    """

    id: UUID
    made_at: datetime
    route: str
    is_route_in_code: bool
    dataset: str
    partition_id: UUID
    slice: str
    version: int | None
    kind: str
    state: str
    reason: str | None
    counts: Counts
    attempts: tuple[Attempt, ...]
    waits_behind: Other | None
    superseded_by: Other | None
    replay_of: Other | None
    last_task: LastTask | None
    decision: Decision | None
    holds: WaitingHolds | None
    row_version: int
    retrying: Retrying | None
    later: tuple[Later, ...]
    caught_up_by: Other | None
    is_stuck_undo: bool = False  # an undo that used its tries, with no task of it still to run (`operating`)


@dataclass(frozen=True)
class _Row(RetryingFacts):
    """A delivery as the query reads it."""

    id: UUID
    made_at: datetime
    route_id: UUID
    route: str
    is_route_in_code: bool
    dataset_id: UUID
    dataset: str
    partition_id: UUID
    values: dict[str, Any]
    labels: dict[str, str]
    version: int | None
    commit_number: int
    kind: str
    state: str
    reason: str | None
    superseded_by_id: UUID | None
    replay_of_id: UUID | None
    decision: Decision | None
    applied: int
    already_current: int
    refused: int
    set_aside: int
    waiting_for_approval: int
    waiting_for_parent: int
    waiting_for_earlier: int
    replaced: int
    row_version: int


_DELIVERY_READ: LiteralString = """
    SELECT d.id, d.created_at AS made_at, d.route_id, r.name AS route, r.is_in_code AS is_route_in_code, d.dataset_id,
        ds.name AS dataset, d.partition_id, p."values", p.labels, v.number AS version, d.commit_number, d.kind, d.state,
        CASE WHEN d.state = 'held' THEN coalesce(d.verdict ->> 'why', d.reason) ELSE d.reason END AS reason,
        d.superseded_by_id, d.replay_of_id, d.applied, d.already_current, d.refused, d.replaced, d.row_version,"""
_DELIVERY_DECISION: LiteralString = """,
        CASE
            WHEN EXISTS (SELECT FROM fcon.waiting_record w WHERE w.tenant_id = %(tenant_id)s
                AND w.released_delivery_id = d.id AND w.waits_for = 'approval') THEN 'approved'
            ELSE (SELECT h.state FROM fcon.hold h WHERE h.tenant_id = %(tenant_id)s AND h.delivery_id = d.id
                AND h.kind = 'delivery' AND h.state IN ('approved', 'rejected') ORDER BY h.decided_at DESC LIMIT 1)
        END AS decision,
"""
_DELIVERY_FROM: LiteralString = """
    FROM fcon.delivery d
    JOIN fcon.catalog_entry r ON r.tenant_id = %(tenant_id)s AND r.id = d.route_id
    JOIN fcon.catalog_entry ds ON ds.tenant_id = %(tenant_id)s AND ds.id = d.dataset_id
    JOIN fcon.partition p ON p.tenant_id = %(tenant_id)s AND p.id = d.partition_id
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = d.version_id"""
_DELIVERY_WHERE: LiteralString = """
    WHERE d.tenant_id = %(tenant_id)s AND d.id = %(id)s
"""
_DELIVERY = (
    _DELIVERY_READ + RETRYING_COLUMNS + _DELIVERY_DECISION + OPEN_NOW + _DELIVERY_FROM + RETRYING + _DELIVERY_WHERE
)
_ATTEMPTS = """
    SELECT number, state, started_at, ended_at, error_kind, error_message AS error FROM fcon.delivery_attempt
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s ORDER BY number
"""
_OTHER = """
    SELECT d.id, v.number AS version FROM fcon.delivery d
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = d.version_id
    WHERE d.tenant_id = %(tenant_id)s AND d.id = %(id)s
"""
# What a waiting delivery waits behind, as `order.start` finds it: an earlier one of its slice not done, else one applying.
_BLOCKER = """
    SELECT d.id, v.number AS version FROM fcon.delivery d
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = d.version_id
    WHERE d.tenant_id = %(tenant_id)s AND d.route_id = %(route_id)s AND d.partition_id = %(partition_id)s
        AND d.id <> %(id)s
        AND (((d.commit_number, d.id) < (%(commit_number)s, %(id)s) AND d.state <> ALL(%(done)s)) OR d.state = 'applying')
    ORDER BY d.commit_number, d.id LIMIT 1
"""
_LAST_TASK = """
    SELECT id, state, row_version FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s ORDER BY created_at DESC, id DESC LIMIT 1
"""
# The later deliveries of the slice that `operating.supersede` lets take a failed one's place: they hold the whole slice.
_LATER = """
    SELECT d.id, v.number AS version, d.state FROM fcon.delivery d
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = d.version_id
    WHERE d.tenant_id = %(tenant_id)s AND d.route_id = %(route_id)s AND d.partition_id = %(partition_id)s
        AND (d.commit_number, d.id) > (%(commit_number)s, %(id)s)
        AND d.state IN ('waiting', 'applying', 'applied', 'failed')
        AND (d.content = 'state' OR (d.content = 'changes' AND v.kind = 'complete'))
    ORDER BY d.commit_number DESC, d.id DESC LIMIT %(limit)s
"""
LATER_SHOWN = 10  # later deliveries a failed one's page offers to supersede it
# The catch-up a skip of the delivery made, as `operating.catch_up_after` names it.
_CAUGHT_UP_BY = """
    SELECT d.id, NULL::int AS version FROM fcon.delivery d
    WHERE d.tenant_id = %(tenant_id)s AND d.route_id = %(route_id)s AND d.partition_id = %(partition_id)s
        AND d.kind = 'catch_up' AND d.reason = %(reason)s
    ORDER BY d.created_at DESC, d.id DESC LIMIT 1
"""
_HOLDS = """
    SELECT count(*) AS count, (array_agg(id ORDER BY created_at, id))[1] AS first FROM fcon.hold
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s AND state = 'waiting'
"""


def show_delivery(store: Store, caller: Caller, delivery_id: UUID) -> ShownDelivery:
    """The delivery `delivery_id`, for an operator or above; raises `NotFoundError` when the tenant has none."""
    require(store, caller, Action.SEE_DELIVERIES)
    with store.transaction(caller.context) as tx:
        row = tx.fetch_one(_Row, _DELIVERY, {"id": delivery_id})
        if row is None:
            raise NotFoundError
        attempts = tuple(tx.fetch_all(Attempt, _ATTEMPTS, {"id": row.id}))
        names = slice_names(tx, dataset_of(tx, row.dataset_id), may_see=caller.may_see_personal_data)
        return ShownDelivery(
            id=row.id,
            made_at=row.made_at,
            route=row.route,
            is_route_in_code=row.is_route_in_code,
            dataset=row.dataset,
            partition_id=row.partition_id,
            slice=names.of(row.values, row.labels),
            version=row.version,
            kind=row.kind,
            state=row.state,
            reason=row.reason,
            counts=_counts(row),
            attempts=attempts,
            waits_behind=_waits_behind(tx, row),
            superseded_by=_other(tx, row.superseded_by_id),
            replay_of=_other(tx, row.replay_of_id),
            last_task=tx.fetch_one(LastTask, _LAST_TASK, {"id": row.id}) if row.state == "failed" else None,
            decision=row.decision,
            holds=_holds(tx, row.id) if caller.may_decide_holds else None,
            row_version=row.row_version,
            retrying=retrying(row, _most_tries(tx, row)) if row.is_retrying else None,
            later=_later(tx, row),
            caught_up_by=_caught_up_by(tx, row),
            is_stuck_undo=is_stuck_reverse(row.state, row.reason) and not has_open_task(tx, row.id),
        )


def _most_tries(tx: Transaction, row: _Row) -> int:
    """The tries the delivery's route gives it now; the setting's default for a route the code no longer declares."""
    try:
        return int(route(tx, row.route_id).setting("tries"))
    except RouteNotInCodeError:
        return int(setting_named(Kind.ROUTE, "tries").default)


def _later(tx: Transaction, row: _Row) -> tuple[Later, ...]:
    """The later deliveries that may supersede the failed delivery; none for one not failed."""
    if row.state != "failed":
        return ()
    place = {"route_id": row.route_id, "partition_id": row.partition_id, "commit_number": row.commit_number}
    return tuple(tx.fetch_all(Later, _LATER, {**place, "id": row.id, "limit": LATER_SHOWN}))


def _caught_up_by(tx: Transaction, row: _Row) -> Other | None:
    """The catch-up made when the delivery was skipped; None for one not skipped, or that needed none."""
    if row.state != "skipped":
        return None
    place = {"route_id": row.route_id, "partition_id": row.partition_id}
    return tx.fetch_one(Other, _CAUGHT_UP_BY, {**place, "reason": f"after skipping {row.id}"})


def _holds(tx: Transaction, delivery_id: UUID) -> WaitingHolds | None:
    """The delivery's holds that wait; None for none."""
    found = tx.fetch_one(WaitingHolds, _HOLDS, {"id": delivery_id})
    return found if found is not None and found.count else None


def _counts(row: _Row) -> Counts:
    """The delivery's counts of changes; of those taken out of it to wait, how many wait now."""
    return Counts(
        row.applied,
        row.already_current,
        row.refused,
        row.set_aside,
        row.waiting_for_approval,
        row.waiting_for_parent,
        row.waiting_for_earlier,
        row.replaced,
    )


def _waits_behind(tx: Transaction, row: _Row) -> Other | None:
    """The delivery a waiting one waits behind; None when it could start, or isn't waiting."""
    if row.state != "waiting":
        return None
    place = {"route_id": row.route_id, "partition_id": row.partition_id, "commit_number": row.commit_number}
    return tx.fetch_one(Other, _BLOCKER, {**place, "id": row.id, "done": sorted(DONE_FOR_ORDERING)})


def _other(tx: Transaction, delivery_id: UUID | None) -> Other | None:
    """The other delivery named; None for none."""
    return None if delivery_id is None else tx.fetch_one(Other, _OTHER, {"id": delivery_id})


# -- the destination's answers -----------------------------------------------------------------


@dataclass(frozen=True)
class AnswerShown:
    """What the destination answered for one change: the record's key, what was asked of it, the outcome and why.

    `destination_id` is hidden from one who may not see personal data when it is, or may be, a key a transform made.
    """

    key: str
    op: str
    outcome: str
    destination_id: str | None
    reason: str | None


_LONGEST_PLACE = 80


_BEFORE_ALL = UUID(int=0)


@dataclass(frozen=True)
class Place:
    """Where a page of answers starts: the delivery's block, the kept block of its answers, and the row in it.

    `text` is how a page says where the next one starts; `place_of` reads it back.
    """

    block_number: int = 0
    answer_id: UUID = _BEFORE_ALL
    row: int = 0

    @property
    def text(self) -> str:
        """The place as one word, `<block>.<answers' id>.<row>`."""
        return f"{self.block_number}.{self.answer_id}.{self.row}"


def place_of(text: str | None) -> Place:
    """The place `Place.text` wrote; the first one for none, or for one that does not read back."""
    parts = (text or "").split(".")
    if len(parts) != 3 or len(text or "") > _LONGEST_PLACE:  # a place's three parts
        return Place()
    block, answer_id, row = parts
    if not (block.isdecimal() and row.isdecimal() and len(block) + len(row) <= 12):  # as many digits as a place has
        return Place()
    try:
        return Place(int(block), UUID(answer_id), int(row))
    except ValueError:
        return Place()


@dataclass(frozen=True)
class AnswersWanted:
    """Which answers a page asks for: of one outcome, of one record's key, from a place on."""

    outcome: str | None = None
    key: str | None = None
    start: Place = field(default_factory=Place)

    def takes(self, answer: KeptAnswer) -> bool:
        """Whether the answer is of the outcome and the key asked for."""
        return self.outcome in (None, answer.outcome) and self.key in (None, answer.key)


@dataclass(frozen=True)
class AnswersPage:
    """A page of a delivery's answers, and where the next look starts: None when there is no more to read.

    `changes` is what was sent, of the same records in the same order, without a value unless
    `sees_values`: the caller may see personal data. `left_out` is what a slice's replacement removed by
    leaving it out, on the first page of the answers of every outcome; None for any other.
    """

    answers: tuple[AnswerShown, ...]
    next: str | None
    changes: tuple[SeenChange, ...] = ()
    left_out: LeftOut | None = None
    sees_values: bool = False


@dataclass(frozen=True)
class _Block:
    """A kept block of answers, without its data, and when it was written."""

    id: UUID
    block_number: int
    at: datetime


_BLOCKS = """
    SELECT id, block_number, created_at AS at FROM fcon.delivery_answer
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s
        AND (block_number, id) >= (%(block_number)s, %(answer_id)s)
    ORDER BY block_number, id LIMIT %(limit)s
"""


@dataclass(frozen=True)
class _Data:
    """A block's bytes."""

    data: bytes


_BLOCK = "SELECT data FROM fcon.delivery_answer WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s AND id = %(id)s"
_COLUMNS = ["change_id", "key", "sent_key", "op", "outcome", "dest_id", "reason"]


@dataclass(frozen=True)
class _Found:
    """That a delivery is there."""

    id: UUID


def delivery_answers(store: Store, caller: Caller, delivery_id: UUID, wanted: AnswersWanted) -> AnswersPage:
    """A page of what the destination answered for the delivery's changes, in the order they were sent, and what was sent.

    A block sent again gives each try's answers. For an operator or above; raises `NotFoundError`
    when the tenant has no such delivery. One whose answers are no longer kept gives none.
    """
    require(store, caller, Action.SEE_DELIVERIES)
    with store.transaction(caller.context) as tx:
        there = "SELECT id FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND id = %(id)s"
        if tx.fetch_one(_Found, there, {"id": delivery_id}) is None:
            raise NotFoundError
        may_see = caller.may_see_personal_data
        found, following = _looked_through(tx, delivery_id, wanted, may_see=may_see)
        is_first = wanted.outcome is None and wanted.start == Place()
        sent = sent_by(tx, delivery_id, found, Wanted(wanted.key, with_left_out=is_first, may_see=may_see))
    shown = tuple(_shown(each, may_see=may_see) for each in found)
    return AnswersPage(shown, following, sent.changes, sent.left_out, sees_values=may_see)


def _looked_through(
    tx: Transaction, delivery_id: UUID, wanted: AnswersWanted, *, may_see: bool
) -> tuple[list[KeptAnswer], str | None]:
    """A page of the answers wanted, and where the next look starts, if there is more."""
    start = wanted.start
    place = {"block_number": start.block_number, "answer_id": start.answer_id}
    blocks = tx.fetch_all(_Block, _BLOCKS, {"delivery_id": delivery_id, **place, "limit": BLOCKS_READ + 1})
    found: list[KeptAnswer] = []
    for block in blocks[:BLOCKS_READ]:
        first = start.row if block.id == start.answer_id else 0
        for row, answer in enumerate(_answers(tx, delivery_id, block, may_see=may_see)):
            if row < first or not wanted.takes(answer):
                continue
            if len(found) == ANSWERS_PAGE:
                return found, Place(block.block_number, block.id, row).text
            found.append(answer)
    more = blocks[BLOCKS_READ:]
    return found, Place(more[0].block_number, more[0].id).text if more else None


def _answers(tx: Transaction, delivery_id: UUID, block: _Block, *, may_see: bool) -> list[KeptAnswer]:
    """The answers of one kept block, with what was sent when `may_see`; none for a block cleaned up since it was listed."""
    kept = tx.fetch_one(_Data, _BLOCK, {"delivery_id": delivery_id, "id": block.id})
    if kept is None:  # pragma: no cover - the transaction's own snapshot, unless a day's partition was dropped
        return []
    columns = [*_COLUMNS, "payload"] if may_see else _COLUMNS
    # pyarrow ships no type information: each row holds these columns, texts or null
    rows = cast(list[dict[str, Any]], read_columns(kept.data, columns).to_pylist())
    return [KeptAnswer(destination_id=row.pop("dest_id"), at=block.at, **row) for row in rows]


def _shown(answer: KeptAnswer, *, may_see: bool) -> AnswerShown:
    """The answer as the page lists it for one who may see personal data, or may not."""
    dest_id = answer.destination_id if may_see else destination_id(answer.destination_id, answer.key, answer.sent_key)
    return AnswerShown(answer.key, answer.op, answer.outcome, dest_id, answer.reason)
