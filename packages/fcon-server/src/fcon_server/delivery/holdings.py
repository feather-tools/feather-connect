"""What a destination has of a delivery's slice, as far as the route sent it (approval-gate, design decision 2).

The approval gate tells a mass delete by it: how many records of the slice are there, and, on a
route that replaces slices, which. Such a route never marks a removed record deleted in its
cross-references, so what is there is what the slice's last applied replacement sent, read from the
ledger's answers. Reads only, and never asks the destination.
"""

from collections import defaultdict
from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from fcon_sdk.core.gate_judging import Holdings
from fcon_server.data.blocks import decode_records
from fcon_server.delivery.ledger import Delivery
from fcon_server.store.transaction import Transaction

_TAKEN = frozenset({"applied", "already_current"})  # the destination has what was sent


@dataclass(frozen=True)
class SliceHoldings:
    """What the destination has of a slice: the gate's `Holdings`, and the change ids of each source key's pieces.

    `pieces` is empty where the route doesn't replace slices, whose deletes name their pieces themselves.
    """

    held: Holdings
    pieces: dict[str, list[str]]


@dataclass(frozen=True)
class _Count:
    """A number a query gives."""

    count: int


# The slice a reference is of is that of the delivery which set it: a record that moved to another
# slice is sent again from there.
_REFERENCED = """
    SELECT count(DISTINCT x.key) AS count FROM fcon.cross_reference x
    JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = x.delivery_id
    WHERE x.tenant_id = %(tenant_id)s AND x.route_id = %(route_id)s AND d.partition_id = %(partition_id)s
        AND NOT x.is_deleted
"""


def referenced(tx: Transaction, delivery: Delivery) -> SliceHoldings:
    """What a route that sends changes has at the destination: its cross-references of the slice, those deleted aside."""
    params = {"route_id": delivery.route_id, "partition_id": delivery.partition_id}
    found = tx.fetch_one(_Count, _REFERENCED, params)
    return SliceHoldings(Holdings(0 if found is None else found.count), {})


@dataclass(frozen=True)
class _SliceCount:
    """How many source records the destination has of a slice."""

    partition_id: UUID
    count: int


_REFERENCED_BY_SLICE = """
    SELECT d.partition_id, count(DISTINCT x.key) AS count FROM fcon.cross_reference x
    JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = x.delivery_id
    WHERE x.tenant_id = %(tenant_id)s AND x.route_id = %(route_id)s AND d.partition_id = ANY(%(partition_ids)s)
        AND NOT x.is_deleted
    GROUP BY d.partition_id
"""


def referenced_by_slice(tx: Transaction, route_id: UUID, partition_ids: Collection[UUID]) -> dict[UUID, int]:
    """How many records a route that sends changes has at the destination of each of these slices, as `referenced` counts them."""
    found = tx.fetch_all(
        _SliceCount, _REFERENCED_BY_SLICE, {"route_id": route_id, "partition_ids": list(partition_ids)}
    )
    return dict.fromkeys(partition_ids, 0) | {each.partition_id: each.count for each in found}


@dataclass(frozen=True)
class AppliedToSlice:
    """A delivery applied to the slice, how many blocks it sent, and for how many the answers are still kept."""

    id: UUID
    blocks: int
    answered: int


# The slice's last replacement, then what was sent to it since, such as a record set aside and sent again.
_SINCE_THE_LAST_REPLACEMENT = """
    WITH applied AS (
        SELECT d.id, d.applied_at, d.content FROM fcon.delivery d
        WHERE d.tenant_id = %(tenant_id)s AND d.route_id = %(route_id)s AND d.partition_id = %(partition_id)s
            AND d.state = 'applied' AND (%(before)s::timestamptz IS NULL OR d.applied_at < %(before)s)
    )
    SELECT a.id,
        (SELECT count(*) FROM fcon.delivery_block b WHERE b.tenant_id = %(tenant_id)s AND b.delivery_id = a.id)
            AS blocks,
        (SELECT count(DISTINCT s.block_number) FROM fcon.delivery_answer s
            WHERE s.tenant_id = %(tenant_id)s AND s.delivery_id = a.id) AS answered
    FROM applied a
    WHERE (a.applied_at, a.id) >= (
        SELECT l.applied_at, l.id FROM applied l WHERE l.content = 'state' ORDER BY l.applied_at DESC, l.id DESC LIMIT 1)
    ORDER BY a.applied_at, a.id
"""


def since_the_last_replacement(
    tx: Transaction, route_id: UUID, partition_id: UUID, before: datetime | None = None
) -> list[AppliedToSlice] | None:
    """The slice's last applied replacement and what was sent to it since, oldest first, as of `before` when given.

    None when some of their answers have expired; empty for a slice never delivered.
    """
    params = {"route_id": route_id, "partition_id": partition_id, "before": before}
    applied = tx.fetch_all(AppliedToSlice, _SINCE_THE_LAST_REPLACEMENT, params)
    return None if any(each.answered < each.blocks for each in applied) else applied


@dataclass(frozen=True)
class _Data:
    """A block of answers' bytes."""

    data: bytes


_ANSWERS = """
    SELECT data FROM fcon.delivery_answer
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s ORDER BY block_number
"""


def taken_answers(tx: Transaction, applied: Sequence[AppliedToSlice]) -> Iterator[dict[str, Any]]:
    """The answers of the deliveries, in order, for the changes the destination took: a delete removes what was there."""
    for sent in applied:
        for block in tx.fetch_all(_Data, _ANSWERS, {"delivery_id": sent.id}):
            yield from (each.fields for each in decode_records(block.data) if each.fields["outcome"] in _TAKEN)


def replaced(tx: Transaction, delivery: Delivery) -> SliceHoldings:
    """What a route that replaces slices has at the destination: what the slice's last applied replacement sent.

    A slice never delivered has nothing. When some of the answers have expired it is not known, and
    the count is None.
    """
    applied = since_the_last_replacement(tx, delivery.route_id, delivery.partition_id)
    if applied is None:
        return SliceHoldings(Holdings(None), {})
    pieces: defaultdict[str, set[str]] = defaultdict(set)
    for answer in taken_answers(tx, applied):
        if answer["op"] == "delete":
            pieces[answer["key"]].discard(answer["change_id"])
        else:
            pieces[answer["key"]].add(answer["change_id"])
    there = {key: sorted(change_ids) for key, change_ids in pieces.items() if change_ids}
    return SliceHoldings(Holdings(len(there), frozenset(there)), there)
