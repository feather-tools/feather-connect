"""What follows a waiting change waits behind it, and goes once that one is decided (approval-gate, design decision 7).

A later change of a record that waits for approval on the route, or waits behind one, is taken out of
its delivery before it is shaped (`split_followers`); so is, once shaped, one of a group of the slice
that waits (`take_out_followers`). Every other change goes. Whatever ends the wait in front calls
`release_freed`, which sends what no longer waits behind anything: the newest change of each record,
read from its version again, through the route's transforms and its gate.

The rows in front are share-locked while a change is put behind them, and whoever decides them locks
them first: so the change behind is seen by the decision, or sees it and goes at once. A route that
replaces slices leaves no record out, so nothing waits behind on it but by the slice's own order.
"""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

from fcon_server.delivery.ledger import Delivery
from fcon_server.delivery.order import Started
from fcon_server.delivery.releasing import Waiting, newest_of, release
from fcon_server.delivery.routes import route
from fcon_server.delivery.sending import Change, running_delivery
from fcon_server.delivery.taking_out import keys_taken_out, take_out
from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class _Id:
    """A row's id."""

    id: UUID


_ANYTHING = """
    SELECT id FROM fcon.waiting_record
    WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s
        AND ((state = 'waiting' AND waits_for IN ('approval', 'earlier') AND delivery_id <> %(delivery_id)s)
            OR (waits_for = 'earlier' AND delivery_id = %(delivery_id)s))
    LIMIT 1
"""


def may_follow(tx: Transaction, delivery: Delivery) -> bool:
    """Whether a change of the delivery may have to wait behind another, or an earlier attempt took one out for it."""
    if route(tx, delivery.route_id).replaces_slices:
        return False
    params = {"route_id": delivery.route_id, "delivery_id": delivery.id}
    return tx.fetch_one(_Id, _ANYTHING, params) is not None


@dataclass(frozen=True)
class _InFront:
    """A waiting change a later one of its key waits behind: its commit, and the group it waits behind itself, if one."""

    key: str
    commit_number: int
    behind_group: str | None


# A record's own commit is its version's, else that of the delivery it first came in: here and below.
_IN_FRONT = """
    SELECT w.key, coalesce(v.commit_number, d.commit_number) AS commit_number,
        CASE w.waits_for WHEN 'earlier' THEN w.group_digest END AS behind_group
    FROM fcon.waiting_record w
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = w.version_id
    JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = coalesce(w.origin_delivery_id, w.delivery_id)
    WHERE w.tenant_id = %(tenant_id)s AND w.route_id = %(route_id)s AND w.key = ANY(%(keys)s) AND w.state = 'waiting'
        AND w.waits_for IN ('approval', 'earlier') AND w.delivery_id <> %(delivery_id)s
    ORDER BY w.id FOR SHARE OF w
"""


def split_followers(tx: Transaction, attempt: Started, changes: Sequence[Change]) -> list[Change]:
    """The changes with no earlier one of their key waiting on the route; the rest wait behind it.

    One an earlier attempt took out is neither taken out twice nor sent. Checked as every sender's
    service is.
    """
    delivery = running_delivery(tx, attempt)
    if not changes or route(tx, delivery.route_id).replaces_slices:
        return list(changes)
    taken_out = keys_taken_out(tx, delivery.id, "earlier")
    left = [change for change in changes if change.key not in taken_out]
    params = {"route_id": delivery.route_id, "delivery_id": delivery.id, "keys": [change.key for change in left]}
    in_front: defaultdict[str, list[_InFront]] = defaultdict(list)
    for row in tx.fetch_all(_InFront, _IN_FRONT, params):
        in_front[row.key].append(row)
    followed = {
        change.key: [each for each in in_front[change.key] if each.commit_number <= change.commit_number]
        for change in left
    }
    groups = {
        key: next((each.behind_group for each in rows if each.behind_group), None) for key, rows in followed.items()
    }
    behind = [(change, {"group_digest": groups[change.key]}) for change in left if followed[change.key]]
    take_out(tx, delivery, "earlier", behind)
    return [change for change in left if not followed[change.key]]


@dataclass(frozen=True)
class _Group:
    """A group that waits in a slice, by its digest, and the commit of the first change of it that waits."""

    digest: str
    commit_number: int


_WAITING_GROUPS = """
    SELECT w.group_digest AS digest, min(coalesce(v.commit_number, d.commit_number)) AS commit_number
    FROM fcon.waiting_record w
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = w.version_id
    JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = coalesce(w.origin_delivery_id, w.delivery_id)
    WHERE w.tenant_id = %(tenant_id)s AND w.route_id = %(route_id)s AND d.partition_id = %(partition_id)s
        AND w.state = 'waiting' AND w.waits_for = 'approval' AND w.group_digest IS NOT NULL
        AND w.delivery_id <> %(delivery_id)s
    GROUP BY w.group_digest
"""


def waiting_groups(tx: Transaction, delivery: Delivery) -> dict[str, int]:
    """The groups of the delivery's slice that wait for approval, by digest: later changes of them wait behind.

    Each with the commit from which on. A group is of one slice, as order is: a department's changes in
    another store follow nothing here.
    """
    ids = {"route_id": delivery.route_id, "delivery_id": delivery.id, "partition_id": delivery.partition_id}
    return {row.digest: row.commit_number for row in tx.fetch_all(_Group, _WAITING_GROUPS, ids)}


# One row in front is enough: while it waits, what is behind does too.
_LOCK_GROUP = """
    SELECT w.id FROM fcon.waiting_record w
    JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = w.delivery_id
    WHERE w.tenant_id = %(tenant_id)s AND w.route_id = %(route_id)s AND d.partition_id = %(partition_id)s
        AND w.state = 'waiting' AND w.waits_for = 'approval' AND w.group_digest = %(digest)s
    ORDER BY w.id LIMIT 1 FOR SHARE OF w
"""


def take_out_followers(tx: Transaction, attempt: Started, changes: Sequence[Change], groups: Mapping[str, str]) -> None:
    """Takes out of the delivery the changes in `groups`, by key: each waits behind the group of this digest.

    One whose group was decided since it was looked up goes at once, in a delivery of its own.
    """
    delivery = running_delivery(tx, attempt)
    where = {"route_id": delivery.route_id, "partition_id": delivery.partition_id}
    waiting = {
        digest
        for digest in sorted(set(groups.values()))
        if tx.fetch_one(_Id, _LOCK_GROUP, {**where, "digest": digest}) is not None
    }
    behind = [(change, {"group_digest": groups[change.key]}) for change in changes if change.key in groups]
    take_out(tx, delivery, "earlier", behind)
    if waiting != set(groups.values()):
        release_freed(tx, delivery.route_id)


@dataclass(frozen=True, kw_only=True)
class _Behind(Waiting):
    """A change that waited behind another, with its dataset and slice."""

    dataset_id: UUID
    partition_id: UUID


_FREED = """
    SELECT w.id, w.route_id, d.id AS delivery_id, w.version_id, w.block_number, w.row_index, w.key, w.row_version,
        coalesce(v.commit_number, d.commit_number) AS commit_number, w.change_id, w.kept_block_id, d.dataset_id,
        d.partition_id
    FROM fcon.waiting_record w
    LEFT JOIN fcon.version v ON v.tenant_id = %(tenant_id)s AND v.id = w.version_id
    JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = coalesce(w.origin_delivery_id, w.delivery_id)
    WHERE w.tenant_id = %(tenant_id)s AND w.route_id = %(route_id)s AND w.waits_for = 'earlier' AND w.state = 'waiting'
        AND NOT EXISTS (
            SELECT FROM fcon.waiting_record a
            JOIN fcon.delivery o ON o.tenant_id = %(tenant_id)s AND o.id = a.delivery_id
            WHERE a.tenant_id = %(tenant_id)s AND a.route_id = %(route_id)s AND a.waits_for = 'approval'
                AND a.state = 'waiting'
                AND (a.key = w.key OR (a.group_digest = w.group_digest AND o.partition_id = d.partition_id)))
    ORDER BY w.id FOR UPDATE OF w
"""


def release_freed(tx: Transaction, route_id: UUID) -> list[UUID]:
    """Releases the route's changes that no longer wait behind anything, one delivery per slice; gives those made.

    Of several of one record the newest goes, and the others are replaced. Called by whatever ended
    the wait of a change for approval, in its transaction.
    """
    slices: defaultdict[tuple[UUID, UUID], list[Waiting]] = defaultdict(list)
    found = {row.id: row for row in tx.fetch_all(_Behind, _FREED, {"route_id": route_id})}
    for row in newest_of(tx, list(found.values())):
        slices[found[row.id].dataset_id, found[row.id].partition_id].append(row)
    made = [release(tx, *of_slice, records, "records") for of_slice, records in sorted(slices.items())]
    return [each for each in made if each is not None]
