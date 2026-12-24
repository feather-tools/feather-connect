"""What a destination has of a delivery's slice, as far as the route sent it (approval-gate, design decision 2).

The approval gate tells a mass delete by it: how many records of the slice are there, and, on a
route that replaces slices, which. Such a route never marks a removed record deleted in its
cross-references, so what is there is what the slice's last applied replacement sent, read from the
ledger's answers. Reads only, and never asks the destination.
"""

from collections import defaultdict
from dataclasses import dataclass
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
class _Sent:
    """A delivery applied to the slice, how many blocks it sent, and for how many the answers are still kept."""

    id: UUID
    blocks: int
    answered: int


# The slice's last replacement, then what was sent to it since, such as a record set aside and sent again.
_SINCE_THE_LAST_REPLACEMENT = """
    WITH applied AS (
        SELECT d.id, d.applied_at, d.content FROM fcon.delivery d
        WHERE d.tenant_id = %(tenant_id)s AND d.route_id = %(route_id)s AND d.partition_id = %(partition_id)s
            AND d.state = 'applied'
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


@dataclass(frozen=True)
class _Data:
    """A block of answers' bytes."""

    data: bytes


_ANSWERS = """
    SELECT data FROM fcon.delivery_answer
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s ORDER BY block_number
"""


def replaced(tx: Transaction, delivery: Delivery) -> SliceHoldings:
    """What a route that replaces slices has at the destination: what the slice's last applied replacement sent.

    A slice never delivered has nothing. When some of the answers have expired it is not known, and
    the count is None.
    """
    params = {"route_id": delivery.route_id, "partition_id": delivery.partition_id}
    pieces: defaultdict[str, set[str]] = defaultdict(set)
    for sent in tx.fetch_all(_Sent, _SINCE_THE_LAST_REPLACEMENT, params):
        if sent.answered < sent.blocks:
            return SliceHoldings(Holdings(None), {})
        for block in tx.fetch_all(_Data, _ANSWERS, {"delivery_id": sent.id}):
            for answer in (record.fields for record in decode_records(block.data)):
                if answer["outcome"] not in _TAKEN:
                    continue
                if answer["op"] == "delete":
                    pieces[answer["key"]].discard(answer["change_id"])
                else:
                    pieces[answer["key"]].add(answer["change_id"])
    there = {key: sorted(change_ids) for key, change_ids in pieces.items() if change_ids}
    return SliceHoldings(Holdings(len(there), frozenset(there)), there)
