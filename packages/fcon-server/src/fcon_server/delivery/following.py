"""How many later changes wait behind what a hold holds (approval-gate, design decision 9).

Every one is counted, though of several of one record only the newest goes (`behind`). Behind a change
of a hold of records are the later ones of its record; behind the hold, those of its groups too.
Behind a delivery held as one is every later version of its slice, which the slice's order keeps
back. Reads only.
"""

from collections import Counter
from dataclasses import dataclass
from uuid import UUID

from fcon_server.delivery import ledger, sending
from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class Following:
    """The later changes behind a hold: how many in all, and of each record's key."""

    count: int
    by_key: Counter[str]


@dataclass(frozen=True)
class _Key:
    """A record's key."""

    key: str


_BEHIND_RECORDS = """
    SELECT e.key FROM fcon.waiting_record e
    JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = e.delivery_id
    WHERE e.tenant_id = %(tenant_id)s AND e.route_id = %(route_id)s AND e.waits_for = 'earlier' AND e.state = 'waiting'
        AND EXISTS (
            SELECT FROM fcon.waiting_record h
            JOIN fcon.delivery o ON o.tenant_id = %(tenant_id)s AND o.id = h.delivery_id
            WHERE h.tenant_id = %(tenant_id)s AND h.hold_id = %(hold_id)s AND h.state = 'waiting'
                AND (h.key = e.key OR (h.group_digest = e.group_digest AND o.partition_id = d.partition_id)))
"""


def behind_records(tx: Transaction, hold_id: UUID, route_id: UUID) -> Following:
    """What waits behind the changes still waiting in a hold of records."""
    found = tx.fetch_all(_Key, _BEHIND_RECORDS, {"hold_id": hold_id, "route_id": route_id})
    return Following(len(found), Counter(row.key for row in found))


@dataclass(frozen=True)
class _Version:
    """A later version of a slice."""

    version_id: UUID


_LATER_VERSIONS = """
    SELECT DISTINCT d.version_id FROM fcon.delivery d
    WHERE d.tenant_id = %(tenant_id)s AND d.route_id = %(route_id)s AND d.partition_id = %(partition_id)s
        AND (d.commit_number, d.id) > (%(commit_number)s, %(id)s) AND d.state = 'waiting' AND d.version_id IS NOT NULL
"""


def behind_delivery(tx: Transaction, delivery_id: UUID) -> Following:
    """What waits behind a delivery held as one: the changes of each later version of its slice still to be sent."""
    held = ledger.read(tx, delivery_id)
    ids = {"id": held.id, "route_id": held.route_id, "partition_id": held.partition_id}
    versions = tx.fetch_all(_Version, _LATER_VERSIONS, {**ids, "commit_number": held.commit_number})
    keys = Counter(key for each in versions for key in sending.keys_of_version(tx, held.dataset_id, each.version_id))
    return Following(keys.total(), keys)
