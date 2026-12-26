"""Taking a source record out of a delivery, to wait for its parent or behind an earlier change (design decisions 7 and 8).

`take_out` adds a waiting record that points to the record where it is stored, so it goes later from
there, through the route's transforms; the delivery counts it and sends the rest. One an attempt
took out already is not taken out twice (`keys_taken_out`). `parents` and `behind` say which wait.
What waits for approval is kept as it would be sent instead: `holding`.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from fcon_server.delivery.ledger import Delivery
from fcon_server.delivery.sending import Change
from fcon_server.delivery.set_aside import replace_retried
from fcon_server.store.tables import DELIVERY, WAITING_RECORD
from fcon_server.store.transaction import Transaction

type WaitsFor = Literal["parent", "earlier"]


@dataclass(frozen=True)
class _Key:
    """A record's key."""

    key: str


_TAKEN_OUT = """
    SELECT key FROM fcon.waiting_record
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s AND waits_for = %(waits_for)s
"""


def keys_taken_out(tx: Transaction, delivery_id: UUID, waits_for: WaitsFor) -> set[str]:
    """The keys an attempt of the delivery took out to wait so, whatever became of them since."""
    params = {"delivery_id": delivery_id, "waits_for": waits_for}
    return {row.key for row in tx.fetch_all(_Key, _TAKEN_OUT, params)}


@dataclass(frozen=True)
class _Counts:
    """How many records a delivery had taken out to wait, and its row version."""

    parent: int
    earlier: int
    row_version: int


_COUNTS = """
    SELECT waiting_for_parent AS parent, waiting_for_earlier AS earlier, row_version FROM fcon.delivery
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""


def take_out(
    tx: Transaction, delivery: Delivery, waits_for: WaitsFor, records: Sequence[tuple[Change, Mapping[str, object]]]
) -> None:
    """Takes these records out of the delivery, locked by the caller, each with the values that say what it waits for.

    A record released into the delivery keeps where it first came from: its version, and the delivery
    whose slice it is read from when it has none.
    """
    if not records:
        return
    for change, values in records:
        origin = change.origin
        where = {
            "version_id": delivery.version_id if origin is None else origin.version_id,
            "origin_delivery_id": None if origin is None else origin.delivery_id,
            "block_number": change.block_number,
            "row_index": change.row_index,
        }
        ids = {"route_id": delivery.route_id, "delivery_id": delivery.id, "key": change.key}
        tx.insert(WAITING_RECORD, {**ids, **where, "waits_for": waits_for, "state": "waiting", **values})
    replace_retried(tx, delivery.id, {change.key for change, _ in records})
    now = tx.fetch_one(_Counts, _COUNTS, {"id": delivery.id})
    if now is None:  # pragma: no cover - the delivery is locked by this transaction
        raise LookupError(delivery.id)
    count = (now.parent if waits_for == "parent" else now.earlier) + len(records)
    tx.update(DELIVERY, {"id": delivery.id}, {f"waiting_for_{waits_for}": count}, now.row_version)
