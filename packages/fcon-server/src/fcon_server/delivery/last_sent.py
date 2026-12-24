"""The record a route last sent to its destination for each change, read from the ledger (approval-gate, decision 6).

The approval gate compares a change with it, and an approver sees it, where the destination's own
value can't be read. A change's cross-reference says which delivery the destination last took it
from, and that delivery's answers hold the record as it was sent. Called by the worker; reads
only, and never asks a destination.

What is given is what was recorded, not quite what was sent. A date or a decimal comes back as its
text. A field the delivery did not send is absent, and so is one that held a secret: the ledger
keeps `****` in its place, so the value is not known, and comparing with the mask would find a
change where there is none. The gate holds a change whose field has no earlier value here.
"""

import json
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from typing import cast
from uuid import UUID

from fcon_sdk.boundary.secrets import MASK
from fcon_sdk.changes import Record
from fcon_server.data.blocks import decode_column, decode_records
from fcon_server.delivery.routes import route
from fcon_server.store.transaction import Transaction

TAKEN = frozenset({"applied", "already_current"})  # the destination holds what was sent
# A delivery in one of these states sent the change, but what the destination holds since is not
# known: a reverse puts back what was there before, and what supersedes a delivery sends its own.
UNDONE = frozenset({"reversing", "reversed", "superseded"})


@dataclass(frozen=True)
class _Reference:
    """The delivery a destination last took a change from: whether it was a delete, or its slice was replaced without it since."""

    change_id: str
    delivery_id: UUID
    delivery_state: str
    is_deleted: bool
    is_left_out: bool


# A route that replaces whole slices never marks a removed key deleted: its record is gone once a
# later delivery of the slice was applied, which would have taken over the reference by sending it.
_REFERENCES = """
    SELECT x.change_id, x.delivery_id, d.state AS delivery_state,
        x.is_deleted, %(replaces_slices)s AND EXISTS (
            SELECT FROM fcon.delivery l
            WHERE l.tenant_id = %(tenant_id)s AND l.route_id = d.route_id AND l.partition_id = d.partition_id
                AND l.content = 'state' AND l.applied_at IS NOT NULL AND l.state <> 'reversed'
                AND (l.commit_number, l.id) > (d.commit_number, d.id)
        ) AS is_left_out
    FROM fcon.cross_reference x
    JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = x.delivery_id
    WHERE x.tenant_id = %(tenant_id)s AND x.route_id = %(route_id)s AND x.change_id = ANY(%(change_ids)s)
"""


def last_sent(tx: Transaction, route_id: UUID, change_ids: Collection[str]) -> dict[str, Record | None]:
    """The record the route last sent for each change id; None when the destination lacks it: never sent, or deleted since.

    A change id is **left out** when its record was sent but what was sent is no longer known: the
    answers expired, or their delivery is being reversed or was superseded. A field is left out of
    its record in the same way when its value is not known (see this file's description), so
    nothing given here is ever a mask.

    Each block of answers is read at most once a call, and one delivery's changes may be spread
    over many: to judge a whole delivery, ask once for all its change ids, not once per block.
    Raises `LookupError` when the route is not in the code.
    """
    params = {
        "route_id": route_id,
        "change_ids": list(change_ids),
        "replaces_slices": route(tx, route_id).replaces_slices,
    }
    records: dict[str, Record | None] = dict.fromkeys(change_ids)
    sent_by: dict[UUID, set[str]] = {}
    for reference in tx.fetch_all(_Reference, _REFERENCES, params):
        if reference.is_left_out:
            continue
        if reference.delivery_state in UNDONE:
            del records[reference.change_id]
        elif not reference.is_deleted:
            del records[reference.change_id]  # not known, until an answer says what was sent
            sent_by.setdefault(reference.delivery_id, set()).add(reference.change_id)
    records.update(recorded(tx, sent_by))
    return records


@dataclass(frozen=True)
class _AnswerBlock:
    """A block of a delivery's answers, by its id."""

    id: UUID
    delivery_id: UUID


@dataclass(frozen=True)
class _Data:
    """A block's bytes."""

    data: bytes


_BLOCKS = """
    SELECT id, delivery_id FROM fcon.delivery_answer
    WHERE tenant_id = %(tenant_id)s AND delivery_id = ANY(%(delivery_ids)s) ORDER BY delivery_id, block_number DESC
"""
_DATA = "SELECT data FROM fcon.delivery_answer WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


def recorded(
    tx: Transaction, sent_by: dict[UUID, set[str]], most_blocks: int | None = None
) -> Iterator[tuple[str, Record]]:
    """Each change id with its record as its delivery's answers keep it; one no answer is kept of is left out.

    Reads one block at a time, so only one is ever in memory, and no more of a delivery once all
    its changes are found. The last answer counts, of a change the delivery sent twice. A page that
    looks says `most_blocks` to look through; what is further on is left out too.
    """
    for block in tx.fetch_all(_AnswerBlock, _BLOCKS, {"delivery_ids": list(sent_by)})[:most_blocks]:
        wanted = sent_by[block.delivery_id]
        if not wanted:
            continue
        found = tx.fetch_one(_Data, _DATA, {"id": block.id})
        if found is None or wanted.isdisjoint(decode_column(found.data, "change_id")):
            continue
        for answer in reversed([record.fields for record in decode_records(found.data)]):
            change_id = str(answer["change_id"])
            if change_id in wanted and answer["outcome"] in TAKEN:
                wanted.remove(change_id)
                yield change_id, known_record(str(answer["payload"]))


def known_record(payload: str) -> Record:
    """The recorded fields, without any whose name or value holds the mask of a secret."""
    record = cast(dict[str, object], json.loads(payload))
    if MASK not in payload:
        return record
    return {name: value for name, value in record.items() if MASK not in json.dumps({name: value})}
