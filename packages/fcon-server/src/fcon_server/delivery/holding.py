"""Holding for approval what a delivery's gate says must wait (approval-gate, design decisions 3 and 7).

`take_out` takes changes out of a delivery, which sends the rest: each is kept as it would be sent
and waits in a waiting record of its own, under a hold of records. The sender commits it before it
writes anything of the block, and a resumed attempt never holds a change twice. `hold_whole` keeps
all of a delivery instead and moves it from applying to held, its attempt ended without spending a
try. What an approver then does with a hold is `holds`'. The rows that say what waits are audited;
what is kept is not, so no row here has a record's value.
"""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from psycopg.types.json import Jsonb

from fcon_server.delivery import kept, ledger, verdicts
from fcon_server.delivery.kept import KeptChange, NewKeptBlock
from fcon_server.delivery.ledger import Delivery
from fcon_server.delivery.order import Started
from fcon_server.delivery.sending import check_running, running_delivery, taken_out
from fcon_server.delivery.set_aside import replace_retried
from fcon_server.delivery.verdicts import KeptVerdict
from fcon_server.store.tables import DELIVERY, DELIVERY_ATTEMPT, HOLD, WAITING_RECORD
from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class ToHold:
    """A change to hold: as it is kept, the digest of the group it waits with (None when it waits alone), the rules it matched.

    `origin_delivery_id` is the delivery its record first came in, when it was released into this one.
    """

    change: KeptChange
    group: str | None = None
    matched: tuple[str, ...] = ()
    origin_delivery_id: UUID | None = None


@dataclass(frozen=True)
class _Open:
    """A hold still to be decided."""

    id: UUID
    row_version: int


# The delivery's hold still to be decided: of one group when `per_group`, whose records all carry its
# digest. Locked, so an approver deciding it meanwhile is waited for, and what is held then gets a new one.
_OPEN_HOLD = """
    SELECT h.id, h.row_version FROM fcon.hold h
    WHERE h.tenant_id = %(tenant_id)s AND h.delivery_id = %(delivery_id)s AND h.kind = 'records' AND h.state = 'waiting'
        AND (NOT %(per_group)s OR EXISTS (
            SELECT FROM fcon.waiting_record w
            WHERE w.tenant_id = %(tenant_id)s AND w.hold_id = h.id AND w.group_digest = %(group)s))
    ORDER BY h.id LIMIT 1 FOR UPDATE OF h
"""


def _hold(tx: Transaction, delivery: Delivery, group: str | None, *, per_group: bool) -> UUID:
    """The delivery's open hold of records, or of this group's, made when there is none."""
    params = {"delivery_id": delivery.id, "group": group, "per_group": per_group}
    found = tx.fetch_one(_Open, _OPEN_HOLD, params)
    if found is None:
        return _new_hold(tx, delivery, "records")
    # A new row version: an approver who read the hold before looks at what it holds now, too.
    tx.update(HOLD, {"id": found.id}, {"state": "waiting"}, found.row_version)
    return found.id


def _new_hold(tx: Transaction, delivery: Delivery, kind: str) -> UUID:
    """Adds a hold of the delivery, waiting; gives its id."""
    values = {"kind": kind, "route_id": delivery.route_id, "dataset_id": delivery.dataset_id}
    return UUID(str(tx.insert(HOLD, {**values, "delivery_id": delivery.id, "state": "waiting"})["id"]))


@dataclass(frozen=True)
class _Count:
    """A delivery's count of changes waiting for approval, and its row version."""

    waiting_for_approval: int
    row_version: int


_COUNT = """
    SELECT waiting_for_approval, row_version FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""


def take_out(tx: Transaction, attempt: Started, block: int, held: Sequence[ToHold], *, per_group: bool = False) -> None:
    """Takes the changes of the delivery's block `block` out of it, to wait for approval; the sender sends the rest.

    One an earlier attempt took out stays as it is. They wait under the delivery's one hold of
    records; with `per_group`, for a route approved by group, under one hold per group. Checked as
    every sender's service is.
    """
    delivery = running_delivery(tx, attempt)
    already = taken_out(tx, delivery.id)
    fresh = [each for each in held if each.change.change_id not in already]
    if not fresh:
        return
    [block_id] = kept.keep(tx, delivery.id, [(block, [each.change for each in fresh])])
    groups = dict.fromkeys(each.group if per_group else None for each in fresh)
    hold_ids = {group: _hold(tx, delivery, group, per_group=per_group) for group in groups}
    for row, each in enumerate(fresh):
        tx.insert_if_absent(
            WAITING_RECORD,
            {
                "route_id": delivery.route_id,
                "delivery_id": delivery.id,
                "origin_delivery_id": each.origin_delivery_id,
                "version_id": each.change.version_id,
                "block_number": each.change.block_number,
                "row_index": each.change.row_index,
                "key": each.change.key,
                "waits_for": "approval",
                "hold_id": hold_ids[each.group if per_group else None],
                "state": "waiting",
                "rule": each.change.rule,
                "group_digest": each.group,
                "change_id": each.change.change_id,
                "kept_block_id": block_id,
                "kept_row": row,
                "change_kind": each.change.kind,
            },
        )
    replace_retried(tx, delivery.id, {each.change.key for each in fresh})
    now = tx.fetch_one(_Count, _COUNT, {"id": delivery.id})
    if now is None:  # pragma: no cover - the delivery is locked by this transaction
        raise LookupError(delivery.id)
    matched = Counter(rule for each in fresh for rule in each.matched)
    values = {
        "waiting_for_approval": now.waiting_for_approval + len(fresh),
        "matched_by_rule": Jsonb(verdicts.matched_with(tx, delivery.id, matched)),
    }
    tx.update(DELIVERY, {"id": delivery.id}, values, now.row_version)


def hold_whole(
    tx: Transaction,
    attempt: Started,
    blocks: Sequence[NewKeptBlock],
    judged: KeptVerdict,
    matched: Counter[str] | None = None,
) -> None:
    """Keeps the whole delivery to wait for approval: applying → held, its attempt ended held, spending no try.

    `blocks` are its changes as they would be sent, those already taken out of it aside; what an
    earlier hold kept of it goes. `matched` counts them by rule. Checked as every sender's service is.
    """
    delivery = running_delivery(tx, attempt)
    running = check_running(tx, attempt)
    kept.drop_whole(tx, delivery.id)
    kept.keep_encoded(tx, delivery.id, blocks)
    ended = {"state": "held", "ended_at": tx.now(), "is_chargeable": False}
    tx.update(DELIVERY_ATTEMPT, {"id": running.id}, ended, running.row_version)
    counts = {"matched_by_rule": Jsonb(verdicts.matched_with(tx, delivery.id, matched or Counter()))}
    ledger.move(tx, delivery, "held", {**judged.as_values(), **counts})
    _new_hold(tx, delivery, "delivery")
