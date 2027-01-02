"""What a sender records: a block done with its answers, then the attempt finished or failed (design decisions 4 and 7).

`block_done` marks a block done once (`ON CONFLICT DO NOTHING` on the delivery and number); a
second call writes nothing else. In the same transaction: the block's answers, per change what
was sent and what the destination answered, as one zstd Parquet block of `fcon.delivery_answer`,
written set-based without an audit record (ADR 0022); the route's cross-references of what was
applied or already current, set-based: a delete marks its row deleted, every row keeps the value
it replaced, and none is written over one applied at a higher commit (each record judged by its
own commit), whose changes count as replaced instead; a set-aside record per refused change; the
delivery's counts; and the route's open set-aside and waiting records of the keys taken that are
older than the delivery, replaced (HC-10; the review's round 2). Every text stored is cleaned by
the sender's masker first.

`finish` applies the delivery once every block is done (the move lets a state delivery's pin go);
`fail` ends the attempt, counting tries from the delivery's last move to waiting or reversing;
`gave_up` says whether that attempt gave the delivery up. An attempt that spends no try (the free
rerun after a token turned down, oauth2-tokens decision 8) is kept with its number and record, so
a resend still sees what it may have sent, but not counted among the tries (`chargeable_tries`, C5).
`fail_unstarted` fails a delivery its sender could not even start, or resume.
"""

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal
from uuid import UUID

from fcon_sdk.core.keys import block_key
from fcon_server.data.blocks import BlockRecord, encode_records
from fcon_server.delivery import behind, kept, ledger, order, parents, resending
from fcon_server.delivery.ledger import Delivery, DeliveryState
from fcon_server.delivery.order import Started, lock_slices
from fcon_server.delivery.routes import route
from fcon_server.delivery.sending import (
    Change,
    Operation,
    Origin,
    blocks_to_send,
    check_running,
    held_newer,
    is_guarded,
    running_delivery,
)
from fcon_server.delivery.set_aside import Record, set_aside
from fcon_server.store.ids import new_id
from fcon_server.store.tables import DELIVERY, DELIVERY_ATTEMPT, DELIVERY_BLOCK, SET_ASIDE_RECORD, WAITING_RECORD
from fcon_server.store.transaction import Transaction

type Outcome = Literal["applied", "already_current", "refused", "skipped", "unanswered"]
REFUSED = "refused by the destination"  # a refusal's reason when the destination gives none
type Masker = Callable[[str], str]
type ErrorKind = Literal["passing", "lasting"]

_TAKEN = frozenset({"applied", "already_current"})  # the destination holds the change: its cross-reference is kept


def unmasked(text: str) -> str:
    """The text as it is: the masker of a sender with no secrets to hide."""
    return text


@dataclass(frozen=True)
class Answer:
    """What the destination answered for one change, with what was sent and where the change's record is."""

    change_id: str
    key: str
    op: Operation
    payload: Any
    outcome: Outcome
    dest_id: str | None = None
    reason: str | None = None
    block_number: int = 0
    row_index: int = 0
    commit_number: int | None = None
    origin: Origin | None = None
    sent_key: str | None = None  # the key the destination got, when a route transform changed it

    @classmethod
    def to(
        cls,
        change: Change,
        outcome: Outcome,
        *,
        dest_id: str | None = None,
        reason: str | None = None,
        payload: Any = None,
    ) -> Answer:
        """The answer to `change`; what was sent is its fields unless `payload` says otherwise."""
        sent = change.fields if payload is None else payload
        return cls(
            change.change_id,
            change.key,
            change.op,
            sent,
            outcome,
            dest_id,
            reason,
            change.block_number,
            change.row_index,
            change.commit_number,
            change.origin,
        )


class BlocksNotDoneError(Exception):
    """A delivery asked to finish with blocks not done."""


def block_done(  # noqa: PLR0913  # the count left out and the masker are options beside what is recorded
    tx: Transaction,
    attempt: Started,
    block: int,
    answers: Sequence[Answer],
    *,
    replaced_before: int = 0,
    mask: Masker = unmasked,
    sent: Sequence[Change] = (),
) -> bool:
    """Marks the block done with its answers; gives False, writing nothing, when it was done already.

    Every sender records through it (the worker, an approval, the command line; a replay, a force
    push and a route's own `Delete()` alike). `sent` are the changes the sender gave the route's
    transforms and destination, none waiting for approval or a parent: one no answer came for (a
    delete with nothing to delete, the route's own `Delete()` or skip) replaces the route's older
    set-aside and waiting records of its key as a taken one does, or a resend would bring back a copy
    older than the route's decision (convention 20; #207).
    `replaced_before` counts the changes `block_changes` left out because the route holds them newer.
    On a parent route, the children waiting for the keys it took are released (`parents`); a released
    delivery settles the set-aside records it retried (`resending`). An open set-aside record of another
    delivery, of a key `sent` whole and taken at its own commit by one that is not released, is closed as
    already delivered (#202 item 10).
    """
    delivery = running_delivery(tx, attempt)
    running = check_running(tx, attempt)
    marked = tx.insert_if_absent(
        DELIVERY_BLOCK,
        {
            "delivery_id": delivery.id,
            "number": block,
            "idempotency_key": block_key(str(delivery.id), block),
            "attempt_id": running.id,
        },
    )
    if marked is None:
        return False
    cleaned = [_cleaned(answer, mask) for answer in answers]
    _write_answers(tx, delivery, running.id, block, cleaned)
    taken = [answer for answer in cleaned if answer.outcome in _TAKEN]
    newer: set[str] = set()
    if is_guarded(tx, delivery):
        pairs = [(answer.change_id, _commit(delivery, answer)) for answer in taken]
        newer = held_newer(tx, delivery.route_id, pairs)
    taken = [answer for answer in taken if answer.change_id not in newer]
    # The parent-key locks come before the cross-references are written: a child splitting at the same
    # time takes the same lock before it reads them, so it sees this parent's references, or this block
    # finds its waiting row (design point 4); taken after, the two would lock in opposite orders.
    parent_keys = parents.children_to_release(tx, delivery.route_id, [a.key for a in taken if a.op != "delete"])
    _write_cross_references(tx, delivery, taken)
    refused = [answer for answer in cleaned if answer.outcome == "refused"]
    if delivery.kind == "released":
        pairs = [(answer.key, answer.reason or REFUSED) for answer in refused]
        reopened = resending.settle_retried(tx, delivery.id, [answer.key for answer in taken], pairs)
        refused = [answer for answer in refused if answer.key not in reopened]
    not_kept = sum(not _set_aside(tx, delivery, answer) for answer in refused)
    counted = [answer for answer in cleaned if answer.change_id not in newer]
    _add_counts(tx, delivery, counted, len(newer) + replaced_before, not_kept)
    answered = {answer.key for answer in cleaned}
    silent = {change.key: change.commit_number for change in sent if change.key not in answered}
    _replace_older(tx, delivery, silent | {answer.key: _commit(delivery, answer) for answer in taken})
    if delivery.kind != "released":  # a released delivery may carry only some pieces of a record (Codex's review)
        # Only a record that went whole: none of its pieces refused, nor held for approval (Codex's review).
        whole = {change.key for change in sent} - {answer.key for answer in cleaned if answer.outcome == "refused"}
        delivered = {answer.key: _commit(delivery, answer) for answer in taken if answer.key in whole}
        resending.close_delivered(tx, delivery.route_id, delivery.id, delivered)
    parents.release_children(tx, delivery.route_id, parent_keys)
    return True


def set_aside_unsent(tx: Transaction, attempt: Started, answers: Sequence[Answer]) -> None:
    """Sets the records of these refused answers aside and counts them, for a delivery that waits whole without them.

    Checked as every sender's service is.
    """
    if not answers:
        return
    delivery = running_delivery(tx, attempt)
    not_kept = sum(not _set_aside(tx, delivery, answer) for answer in answers)
    _add_counts(tx, delivery, list(answers), 0, not_kept)


def _commit(delivery: Delivery, answer: Answer) -> int:
    """The commit of the answer's record: its own when it carries one, else the delivery's."""
    return delivery.commit_number if answer.commit_number is None else answer.commit_number


def _cleaned(answer: Answer, mask: Masker) -> Answer:
    """The answer with its reason cleaned by the masker."""
    if answer.reason is None:
        return answer
    return replace(answer, reason=mask(answer.reason))


_ANSWER_ROWS = """
    CREATE TEMPORARY TABLE IF NOT EXISTS new_answer (
        tenant_id text NOT NULL, id uuid NOT NULL, attempt_id uuid NOT NULL, delivery_id uuid NOT NULL,
        block_number integer NOT NULL, row_count integer NOT NULL, data bytea NOT NULL
    ) ON COMMIT DROP
"""
_WRITE_ANSWERS = """
    INSERT INTO fcon.delivery_answer
        (tenant_id, id, created_at, created_by, attempt_id, delivery_id, block_number, row_count, data)
    SELECT a.tenant_id, a.id, %(stamped_at)s, %(stamped_by)s, a.attempt_id, a.delivery_id, a.block_number,
        a.row_count, a.data
    FROM pg_temp.new_answer a WHERE a.tenant_id = %(tenant_id)s
"""


def _write_answers(tx: Transaction, delivery: Delivery, attempt_id: UUID, block: int, answers: list[Answer]) -> None:
    """Writes the block's answers as one Parquet block, set-based, with no audit record (ADR 0022)."""
    records = [
        BlockRecord(
            {
                "change_id": answer.change_id,
                "key": answer.key,
                "sent_key": answer.sent_key or answer.key,
                "op": answer.op,
                "payload": json.dumps(answer.payload, default=str, sort_keys=True),
                "outcome": answer.outcome,
                "dest_id": answer.dest_id,
                "reason": answer.reason,
            }
        )
        for answer in answers
    ]
    tx.execute(_ANSWER_ROWS)
    row = (new_id(), attempt_id, delivery.id, block, len(records), encode_records(records))
    tx.copy_rows("new_answer", ["id", "attempt_id", "delivery_id", "block_number", "row_count", "data"], [row])
    tx.execute(_WRITE_ANSWERS, tx.stamp())
    tx.execute("DELETE FROM pg_temp.new_answer")


_TAKEN_ROWS = """
    CREATE TEMPORARY TABLE IF NOT EXISTS taken_change (
        tenant_id text NOT NULL, id uuid NOT NULL, key text COLLATE pg_c_utf8 NOT NULL,
        change_id text COLLATE pg_c_utf8 NOT NULL, destination_id text, is_delete boolean NOT NULL,
        applied_commit bigint NOT NULL
    ) ON COMMIT DROP
"""
# A delete keeps its row, marked deleted (round 2); an update keeps the value it replaced, which
# reversing this delivery puts back (round 3); never over a row applied at a higher commit.
_KEEP_TAKEN = """
    INSERT INTO fcon.cross_reference AS x (tenant_id, id, route_id, dataset_id, key, change_id, destination_id,
        delivery_id, applied_commit, is_deleted, created_at, created_by, updated_at, updated_by, row_version)
    SELECT c.tenant_id, c.id, %(route_id)s, %(dataset_id)s, c.key, c.change_id, c.destination_id, %(delivery_id)s,
        c.applied_commit, c.is_delete, %(stamped_at)s, %(stamped_by)s, %(stamped_at)s, %(stamped_by)s, 1
    FROM pg_temp.taken_change c WHERE c.tenant_id = %(tenant_id)s
    ON CONFLICT (tenant_id, route_id, change_id) DO UPDATE SET
        key = EXCLUDED.key, destination_id = coalesce(EXCLUDED.destination_id, x.destination_id),
        delivery_id = EXCLUDED.delivery_id, applied_commit = EXCLUDED.applied_commit, is_deleted = EXCLUDED.is_deleted,
        prev_dest_id = x.destination_id, prev_applied_commit = x.applied_commit, prev_delivery_id = x.delivery_id,
        prev_is_deleted = x.is_deleted,
        updated_at = EXCLUDED.updated_at, updated_by = EXCLUDED.updated_by, row_version = x.row_version + 1
    WHERE x.applied_commit <= EXCLUDED.applied_commit
"""


def _write_cross_references(tx: Transaction, delivery: Delivery, taken: list[Answer]) -> None:
    """Keeps the route's cross-references of the changes the destination holds, set-based (ADR 0022).

    A delete marks its row deleted; each row keeps the value it replaces, unless one applied at a
    higher commit is there.
    """
    if not taken:
        return
    tx.execute(_TAKEN_ROWS)
    rows = [
        (new_id(), answer.key, answer.change_id, answer.dest_id, answer.op == "delete", _commit(delivery, answer))
        for answer in taken
    ]
    tx.copy_rows("taken_change", ["id", "key", "change_id", "destination_id", "is_delete", "applied_commit"], rows)
    params = {"route_id": delivery.route_id, "dataset_id": delivery.dataset_id, "delivery_id": delivery.id}
    tx.execute(_KEEP_TAKEN, {**params, **tx.stamp()})
    tx.execute("DELETE FROM pg_temp.taken_change")


def _set_aside(tx: Transaction, delivery: Delivery, answer: Answer) -> bool:
    """Sets the refused change's record aside on the route, with the reason; False when the route holds it newer."""
    origin = answer.origin or Origin(delivery.version_id, delivery.id)  # a released record's own, else the delivery's
    where = (origin.version_id, answer.block_number, answer.row_index, answer.key)
    reason = answer.reason or REFUSED
    commit = _commit(delivery, answer)
    return set_aside(
        tx, Record(delivery.dataset_id, delivery.route_id, *where, "refused", reason, origin.delivery_id, commit)
    )


@dataclass(frozen=True)
class _Counts:
    """The delivery's counts as they stand, and its row version."""

    applied: int
    already_current: int
    refused: int
    set_aside: int
    replaced: int
    row_version: int


_COUNTS = """
    SELECT applied, already_current, refused, set_aside, replaced, row_version FROM fcon.delivery
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""


def _add_counts(tx: Transaction, delivery: Delivery, answers: list[Answer], replaced: int, not_kept: int) -> None:
    """Adds the block's answers to the delivery's counts, and `replaced`: the changes the route holds newer.

    `answers` leaves those out, so none counts twice. `not_kept` refused ones were not set aside, the
    route's open set-aside row of their key holding a newer record: they count as replaced (round 12).
    """
    now = tx.fetch_one(_Counts, _COUNTS, {"id": delivery.id})
    if now is None:  # pragma: no cover - the delivery is locked by this transaction
        raise LookupError(delivery.id)
    outcomes = [answer.outcome for answer in answers]
    refused = outcomes.count("refused")
    values = {
        "applied": now.applied + outcomes.count("applied"),
        "already_current": now.already_current + outcomes.count("already_current"),
        "refused": now.refused + refused,
        "set_aside": now.set_aside + refused - not_kept,
        "replaced": now.replaced + replaced + not_kept,
    }
    tx.update(DELIVERY, {"id": delivery.id}, values, now.row_version)


@dataclass(frozen=True)
class _Open:
    """An open set-aside record, or a waiting record, to replace; the block that keeps the latter's change, if one does."""

    id: UUID
    row_version: int
    kept_block_id: UUID | None


# Each one's own commit: its version's, else the delivery's that set it aside or took it out. One given back
# by a skipped released delivery goes at the same commit too, once a slice's state has sent it: resent, it
# would go twice. Not for one of the same delivery, which may have been a piece of the record only.
_OPEN_SET_ASIDE = """
    SELECT s.id, s.row_version, NULL::uuid AS kept_block_id FROM fcon.set_aside_record s
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = s.version_id
    LEFT JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = s.delivery_id
    JOIN unnest(%(keys)s::text[], %(commits)s::bigint[]) AS t (key, commit_number) ON t.key = s.key
    WHERE s.tenant_id = %(tenant_id)s AND s.route_id = %(route_id)s AND s.state = 'open'
        AND (coalesce(v.commit_number, d.commit_number) < t.commit_number
            OR (%(sends_state)s AND s.reason_kind = 'skipped' AND s.delivery_id <> %(delivery_id)s
                AND coalesce(v.commit_number, d.commit_number) = t.commit_number))
    ORDER BY s.id FOR UPDATE OF s
"""
_WAITING = """
    SELECT w.id, w.row_version, w.kept_block_id FROM fcon.waiting_record w
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = w.version_id
    JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = coalesce(w.origin_delivery_id, w.delivery_id)
    JOIN unnest(%(keys)s::text[], %(commits)s::bigint[]) AS t (key, commit_number) ON t.key = w.key
    WHERE w.tenant_id = %(tenant_id)s AND w.route_id = %(route_id)s AND w.state = 'waiting'
        AND coalesce(v.commit_number, d.commit_number) < t.commit_number
    ORDER BY w.id FOR UPDATE OF w
"""


def _replace_older(tx: Transaction, delivery: Delivery, taken: Mapping[str, int]) -> None:
    """Replaces the route's open set-aside and waiting records older than the record taken of their key (HC-10, round 2).

    `taken` has each key with its record's own commit, which in a released delivery is not the delivery's.
    """
    if not taken:
        return
    params = {"route_id": delivery.route_id, "keys": list(taken), "commits": list(taken.values())}
    # Waiting rows before set-aside rows: the order deciding a hold and setting a waiting record aside lock them in.
    waiting = tx.fetch_all(_Open, _WAITING, params)
    for found in waiting:
        tx.update(WAITING_RECORD, {"id": found.id}, {"state": "replaced"}, found.row_version)
    if waiting:
        kept.drop_decided(tx, [found.kept_block_id for found in waiting])
        behind.release_freed(tx, delivery.route_id)
    params |= {"sends_state": delivery.content == "state", "delivery_id": delivery.id}
    for found in tx.fetch_all(_Open, _OPEN_SET_ASIDE, params):
        tx.update(SET_ASIDE_RECORD, {"id": found.id}, {"state": "replaced"}, found.row_version)


def finish(tx: Transaction, attempt: Started) -> None:
    """Applies the delivery: its attempt succeeded, its pinned commit let go; a released one closes what it still retries.

    Raises `BlocksNotDoneError` while a block is not done, and `LeaseLostError` as every service.
    """
    left = blocks_to_send(tx, attempt)
    if left:
        raise BlocksNotDoneError(f"delivery {attempt.delivery_id} has {len(left)} block(s) not done")
    delivery = running_delivery(tx, attempt)
    running = check_running(tx, attempt)
    tx.update(DELIVERY_ATTEMPT, {"id": running.id}, {"state": "succeeded", "ended_at": tx.now()}, running.row_version)
    if delivery.kind == "released":
        resending.close_unanswered(tx, delivery.id)
    ledger.move(tx, delivery, "applied")


@dataclass(frozen=True)
class _Tries:
    """The tries a delivery's attempts have spent."""

    tries: int


# The chargeable attempts since the delivery's last move to waiting or reversing, up to this one.
_CHARGEABLE = """
    SELECT count(*) AS tries FROM fcon.delivery_attempt
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s AND is_chargeable
        AND number BETWEEN %(since)s AND %(number)s
"""


def chargeable_tries(tx: Transaction, attempt: Started) -> int:
    """The tries the delivery has spent up to this attempt, since its last move to waiting or reversing (round 2).

    Only chargeable attempts count: the free rerun's does not (C5).
    """
    delivery = ledger.read(tx, attempt.delivery_id)
    params = {"delivery_id": attempt.delivery_id, "since": delivery.tries_from_attempt, "number": attempt.attempt}
    found = tx.fetch_one(_Tries, _CHARGEABLE, params)
    return 0 if found is None else found.tries


def fail(  # noqa: PLR0913  # the masker and whether it spends a try are options beside the error
    tx: Transaction,
    attempt: Started,
    kind: ErrorKind,
    message: str,
    *,
    mask: Masker = unmasked,
    chargeable: bool = True,
) -> DeliveryState:
    """Ends the attempt with the error, its message cleaned by the masker; gives the delivery's state after.

    The tries count from the delivery's last move to waiting or reversing (`chargeable_tries`). A
    lasting error, or a passing one at the route's last try, fails the delivery; a reverse instead
    stays reversing, saying it is stuck (round 3). Another passing error ends the attempt `retried`
    and leaves the delivery as it was, for the next run. An attempt not `chargeable` is kept but
    spends no try (C5), so it never fails the delivery for its tries, even when they were lowered
    meanwhile (adversarial round 3: a budget wait would leave a failed delivery with a waiting task).
    """
    delivery = running_delivery(tx, attempt)
    running = check_running(tx, attempt)
    tries = int(route(tx, delivery.route_id).setting("tries"))
    spent = chargeable_tries(tx, attempt) - (not chargeable)  # this attempt, running, is counted as chargeable
    gives_up = kind == "lasting" or (chargeable and spent >= tries)  # one spending no try never uses up the last
    cleaned = mask(message)
    values = {"error_kind": kind, "error_message": cleaned, "ended_at": tx.now(), "is_chargeable": chargeable}
    state = "failed" if gives_up else "retried"
    tx.update(DELIVERY_ATTEMPT, {"id": running.id}, {"state": state, **values}, running.row_version)
    if not gives_up:
        return delivery.state
    if delivery.state == "reversing":
        stuck = {"reason": f"the reverse is stuck: {cleaned}"}
        tx.update(DELIVERY, {"id": delivery.id}, stuck, delivery.row_version)
        return "reversing"
    ledger.move(tx, delivery, "failed")
    return "failed"


@dataclass(frozen=True)
class _AttemptState:
    """An attempt's state."""

    state: str


_ATTEMPT_STATE = """
    SELECT state FROM fcon.delivery_attempt
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s AND number = %(number)s
"""


def gave_up(tx: Transaction, attempt: Started) -> bool:
    """Whether the attempt, ended by `fail`, gave the delivery up: it failed, or its reverse is stuck."""
    found = tx.fetch_one(_AttemptState, _ATTEMPT_STATE, {"delivery_id": attempt.delivery_id, "number": attempt.attempt})
    return found is not None and found.state == "failed"


@dataclass(frozen=True)
class _Number:
    """A number a query gives."""

    number: int


_LAST_NUMBER = """
    SELECT coalesce(max(number), 0) AS number FROM fcon.delivery_attempt
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s
"""


# What a delivery failed with its task, whose worker died three times, says (#202 group 2 B; `engine.sweeper`).
WORKER_DIED = (
    "its worker died 3 times while sending it: look at the workers' log for its task, then retry it, or skip it"
    " once the destination is checked; an undo, try the undo again, or give it up once the destination is checked"
)
_UNSTARTED = frozenset({"waiting", "applying", "reversing"})  # the states `fail_unstarted` fails a delivery in


def fail_unstarted(tx: Transaction, delivery_id: UUID, message: str, *, mask: Masker = unmasked) -> None:
    """Fails, as lasting, a delivery its sender could not start or resume: its slice can no longer be read, or its sign-in failed.

    One attempt is added that failed at once with the message, cleaned by the masker. The ledger
    has no move from waiting to failed, so a waiting delivery goes through applying first, as a
    start would take it. One applying, resumed after its token was turned down (oauth2-tokens
    decision 8), fails as it is; a reverse stays reversing, saying it is stuck, as `fail` leaves
    one. A delivery in any other state, or one another sender is delivering (a live attempt),
    raises `StateMoveError`. The route and slice's lock is taken before the delivery's row (#36's
    order).
    """
    found = ledger.read(tx, delivery_id)
    lock_slices(tx, [(found.route_id, found.partition_id)])
    held = ledger.read(tx, delivery_id, held=True)
    if held.state not in _UNSTARTED:
        raise ledger.StateMoveError(f"a {held.state} delivery is not failed unstarted")
    if order.is_being_delivered(tx, held):
        raise ledger.StateMoveError("another sender is delivering it")
    if held.state == "waiting":
        ledger.move(tx, held, "applying")
    last = tx.fetch_one(_Number, _LAST_NUMBER, {"delivery_id": delivery_id})
    if last is None:  # pragma: no cover - an aggregate always gives its one row
        raise LookupError(delivery_id)
    number = last.number + 1
    ended = {"state": "failed", "error_kind": "lasting", "error_message": mask(message), "ended_at": tx.now()}
    tx.insert(DELIVERY_ATTEMPT, {"delivery_id": delivery_id, "number": number, "started_at": tx.now(), **ended})
    after = ledger.read(tx, delivery_id, held=True)
    if after.state == "reversing":
        tx.update(
            DELIVERY, {"id": delivery_id}, {"reason": f"the reverse is stuck: {mask(message)}"}, after.row_version
        )
        return
    ledger.move(tx, after, "failed")
