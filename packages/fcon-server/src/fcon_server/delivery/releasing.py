"""Letting a waiting record go, or setting it aside: what every end of a wait shares (nine rounds, decisions 7 to 9).

A record waits for an approver (`holds`), for its parent (`parents`), or behind an earlier change of
it that waits (`behind`). When its wait ends it goes in a `released` delivery of its route and
slice (`release`), or is set aside on its route (`set_aside_waiting`).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from fcon_server.delivery.ledger import Content
from fcon_server.delivery.making import NewDelivery, add_delivery
from fcon_server.delivery.routes import route
from fcon_server.delivery.set_aside import Record, set_aside
from fcon_server.store.tables import WAITING_RECORD
from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class Waiting:
    """A waiting record as releasing or setting aside needs it: where it points, its key, its record's commit.

    `delivery_id` is the delivery its record first came in, whatever released it since.

    One waiting for approval also has its change id and the block that keeps it.
    """

    id: UUID
    route_id: UUID
    delivery_id: UUID
    version_id: UUID | None
    block_number: int
    row_index: int
    key: str
    row_version: int
    commit_number: int | None
    change_id: str | None = None
    kept_block_id: UUID | None = None


def newest_of(tx: Transaction, records: Sequence[Waiting]) -> list[Waiting]:
    """The newest of the records per change id, or per key where nothing is kept; the older ones are replaced."""
    newest: dict[str, Waiting] = {}
    for record in sorted(records, key=lambda each: (each.commit_number or 0, each.id)):
        copy_of = record.change_id or record.key
        if (older := newest.get(copy_of)) is not None:
            tx.update(WAITING_RECORD, {"id": older.id}, {"state": "replaced"}, older.row_version)
        newest[copy_of] = record
    return list(newest.values())


def release(
    tx: Transaction, dataset_id: UUID, partition_id: UUID, records: Sequence[Waiting], content: Content
) -> UUID | None:
    """Makes one `released` delivery of the route's waiting records in the slice, at the highest of their commits.

    With the content `records` it reads each record again and puts it through the route's transforms
    and its gate; with `kept` it sends each change as it was kept, one per change id, so every piece
    of a split record goes. Which they are is fixed now: the records are marked released by it, and
    a later release makes a new delivery (round 10). Of two copies of one, only the newer goes; the
    older is replaced.
    """
    newest = newest_of(tx, records)
    commit = max(record.commit_number or 0 for record in newest)
    new = NewDelivery(partition_id, None, commit, "released", content)
    made = add_delivery(tx, dataset_id, route(tx, records[0].route_id), new)
    for record in newest:
        values = {"state": "released", "released_delivery_id": made}
        tx.update(WAITING_RECORD, {"id": record.id}, values, record.row_version)
    return made


def set_aside_waiting(tx: Transaction, dataset_id: UUID, record: Waiting, kind: str, reason: str) -> None:
    """Sets a waiting record aside on its route, with the reason's kind and text, always in a set-aside row.

    When the key's open row there holds a newer record, the waiting record is replaced instead (round 12).
    """
    where = (record.route_id, record.version_id, record.block_number, record.row_index, record.key)
    commit = record.commit_number or 0
    kept = set_aside(tx, Record(dataset_id, *where, kind, reason, record.delivery_id, commit))
    tx.update(WAITING_RECORD, {"id": record.id}, {"state": "set_aside" if kept else "replaced"}, record.row_version)
