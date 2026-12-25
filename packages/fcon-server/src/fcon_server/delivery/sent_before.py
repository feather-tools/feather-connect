"""What a destination had of a record just before a change of it was sent, as the ledger tells it (dashboard-pages, design decision 13).

The approval gate compares a change with what is there as it is sent (`last_sent`); a page that looks
back compares it with what was there then. A change's cross-reference names the last delivery that sent
it and the one before; for a change sent again since, the route's earlier answers are looked through,
newest first, in every slice, since a record that moved was sent from another. What a superseded delivery
sent was there until the one after it. At most `MOST_BLOCKS` blocks of answers are read either way, of at
most `MOST_DELIVERIES` deliveries, and what they don't tell, or the retention has deleted, is
`NoRecord.NOT_KNOWN`. Reads only, never a destination;
what it gives is record data.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from fcon_sdk.changes import Record
from fcon_sdk.core.gate import NoRecord
from fcon_server.data.blocks import decode_column, decode_records
from fcon_server.delivery import holdings
from fcon_server.delivery.last_sent import TAKEN, known_record, recorded
from fcon_server.store.transaction import Transaction

MOST_BLOCKS = 200  # blocks of answers one look goes back
MOST_DELIVERIES = 1_000  # the route's deliveries they are looked for in, those made last before the look
# What such a delivery sent was, or is being, taken back: from when, its last move says.
_TAKEN_BACK = ("reversing", "reversed")


@dataclass(frozen=True)
class SentAt:
    """Where a change was sent: the delivery, its slice, and when the destination's answer was written."""

    delivery_id: UUID
    partition_id: UUID
    at: datetime


@dataclass(frozen=True)
class _Reference:
    """A change's cross-reference: when it was first taken, the last delivery that sent it and the one before.

    Of each delivery, whether it deleted the record, and whether it was undone since.
    """

    change_id: str
    delivery_id: UUID
    created_at: datetime
    updated_at: datetime
    is_deleted: bool
    is_undone: bool
    prev_delivery_id: UUID | None
    prev_is_deleted: bool
    prev_is_undone: bool


_REFERENCES = """
    SELECT x.change_id, x.delivery_id, x.created_at, x.updated_at, x.is_deleted,
        d.state = ANY(%(undone)s) AS is_undone, x.prev_delivery_id, coalesce(x.prev_is_deleted, false) AS prev_is_deleted,
        coalesce(p.state = ANY(%(undone)s), false) AS prev_is_undone
    FROM fcon.cross_reference x
    JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = x.delivery_id
    LEFT JOIN fcon.delivery p ON p.tenant_id = %(tenant_id)s AND p.id = x.prev_delivery_id
    WHERE x.tenant_id = %(tenant_id)s AND x.route_id = %(route_id)s AND x.change_id = ANY(%(change_ids)s)
"""


def records_before(tx: Transaction, route_id: UUID, sent: Mapping[str, SentAt]) -> dict[str, Record | NoRecord]:
    """What the destination had of each change's record when it was sent, by change id; for a route that sends changes.

    A change without a cross-reference was never taken, so its record was not there.
    """
    before: dict[str, Record | NoRecord] = dict.fromkeys(sent, NoRecord.NOT_THERE)
    sent_by: dict[UUID, set[str]] = {}
    further_back: dict[str, SentAt] = {}
    params = {"route_id": route_id, "change_ids": list(sent), "undone": list(_TAKEN_BACK)}
    for reference in tx.fetch_all(_Reference, _REFERENCES, params):
        change_id = reference.change_id
        earlier = _delivery_before(reference, sent[change_id])
        if earlier is NoRecord.NOT_THERE:
            continue
        before[change_id] = NoRecord.NOT_KNOWN  # until an answer says what was sent
        if isinstance(earlier, UUID):
            sent_by.setdefault(earlier, set()).add(change_id)
        else:
            further_back[change_id] = sent[change_id]
    before.update(recorded(tx, sent_by, MOST_BLOCKS))
    before.update(_looked_back(tx, route_id, further_back))
    return before


def _delivery_before(reference: _Reference, sent: SentAt) -> UUID | NoRecord:
    """The delivery that sent the record before `sent`; that it was not there; or `NOT_KNOWN`, when the reference doesn't tell."""
    if reference.created_at >= sent.at:
        return NoRecord.NOT_THERE  # taken for the first time then, or since
    if reference.delivery_id == sent.delivery_id and reference.prev_delivery_id is not None:
        earlier, is_deleted, is_undone = reference.prev_delivery_id, reference.prev_is_deleted, reference.prev_is_undone
    elif reference.updated_at < sent.at:
        earlier, is_deleted, is_undone = reference.delivery_id, reference.is_deleted, reference.is_undone
    else:
        return NoRecord.NOT_KNOWN  # sent again since, or put back by a reverse, which leaves no word of what was before
    if is_undone:
        return NoRecord.NOT_KNOWN
    return NoRecord.NOT_THERE if is_deleted else earlier


@dataclass(frozen=True)
class _Answers:
    """A block of a delivery's answers, when it was written, and the delivery's state, with when it came to it."""

    id: UUID
    at: datetime
    state: str
    since: datetime

    def was_there(self, at: datetime) -> bool | None:
        """Whether what it sent was still there at `at`; None when that is not known, as it was being taken back or was later."""
        if self.state not in _TAKEN_BACK:
            return True
        return False if self.state == "reversed" and self.since < at else None


@dataclass(frozen=True)
class _Data:
    """A block's bytes."""

    data: bytes


_EARLIER = """
    SELECT a.id, a.created_at AS at, d.state, d.updated_at AS since FROM (
        SELECT e.id, e.state, e.created_at, e.updated_at FROM fcon.delivery e
        WHERE e.tenant_id = %(tenant_id)s AND e.route_id = %(route_id)s AND e.created_at < %(before)s
        ORDER BY e.created_at DESC, e.id DESC LIMIT %(deliveries)s
    ) d
    JOIN fcon.delivery_answer a ON a.tenant_id = %(tenant_id)s AND a.delivery_id = d.id
        AND a.created_at >= d.created_at AND a.created_at < %(before)s
    ORDER BY a.created_at DESC, a.id DESC LIMIT %(limit)s
"""
_DATA = "SELECT data FROM fcon.delivery_answer WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


def _looked_back(tx: Transaction, route_id: UUID, sent: Mapping[str, SentAt]) -> dict[str, Record | NoRecord]:
    """What the route's earlier answers say was there of each record, looked through newest first; one they don't tell is left out."""
    if not sent:
        return {}
    found: dict[str, Record | NoRecord] = {}
    params = {
        "route_id": route_id,
        "deliveries": MOST_DELIVERIES,
        "before": max(each.at for each in sent.values()),
        "limit": MOST_BLOCKS,
    }
    for block in tx.fetch_all(_Answers, _EARLIER, params):
        wanted = {
            change_id: was_there
            for change_id, each in sent.items()
            if change_id not in found and block.at < each.at and (was_there := block.was_there(each.at)) is not False
        }
        kept = tx.fetch_one(_Data, _DATA, {"id": block.id}) if wanted else None
        if kept is None or wanted.keys().isdisjoint(decode_column(kept.data, "change_id")):
            continue
        for answer in (each.fields for each in decode_records(kept.data)):
            if answer["change_id"] in wanted and answer["outcome"] in TAKEN:
                change_id = str(answer["change_id"])
                found[change_id] = _as_sent(answer) if wanted[change_id] else NoRecord.NOT_KNOWN
    return found


def _as_sent(answer: Mapping[str, object]) -> Record | NoRecord:
    """What the destination had once it took the change."""
    return NoRecord.NOT_THERE if answer["op"] == "delete" else known_record(str(answer["payload"]))


@dataclass(frozen=True)
class Held:
    """A record the destination had: its source key, and its fields as they were sent."""

    key: str
    record: Record = field(repr=False)


def slice_before(tx: Transaction, route_id: UUID, partition_id: UUID, at: datetime) -> dict[str, Held] | None:
    """What the destination had of the slice at `at`, by change id, on a route that replaces whole slices.

    None when it is not known: its answers are no longer all kept, or are more than a look reads.
    """
    applied = holdings.since_the_last_replacement(tx, route_id, partition_id, before=at)
    if applied is None or sum(each.blocks for each in applied) > MOST_BLOCKS:
        return None
    there: dict[str, Held] = {}
    for answer in holdings.taken_answers(tx, applied):
        if answer["op"] == "delete":
            there.pop(answer["change_id"], None)
        else:
            there[answer["change_id"]] = Held(answer["key"], known_record(str(answer["payload"])))
    return there
