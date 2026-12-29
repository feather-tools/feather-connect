"""A force push's records found unchanged, sent again to the routes ticked (sync-by-id, design decision 4; ADR 0060).

The event seal calls `force_push` in its transaction, after it marked its events: for each force
push whose events it answered unchanged, one forced delivery per route ticked that is on, of the
seal's slice, listing those keys (`delivery.forcing`). A record that changed is sent by the
version's live delivery to every route instead, so it gets no forced delivery; a sync that is no
force push gets none either.
"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from fcon_server.delivery.forcing import add_forced
from fcon_server.delivery.order import lock_slices
from fcon_server.delivery.routes import routes_of
from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class _Forced:
    """A force push and the routes it ticked."""

    id: UUID
    route_ids: list[UUID]


_FORCED = """
    SELECT r.id, coalesce(array_agg(s.route_id ORDER BY s.route_id) FILTER (WHERE s.id IS NOT NULL), '{}') AS route_ids
    FROM fcon.sync_request r
    LEFT JOIN fcon.sync_route s ON s.tenant_id = %(tenant_id)s AND s.sync_request_id = r.id
    WHERE r.tenant_id = %(tenant_id)s AND r.id = ANY(%(ids)s) AND r.is_force
    GROUP BY r.id
    ORDER BY r.id
"""


def force_push(tx: Transaction, dataset_id: UUID, partition_id: UUID, unchanged: Sequence[tuple[UUID, str]]) -> None:
    """Makes the forced deliveries of the slice's events of syncs answered unchanged, each given as its sync and key.

    The route-and-slice locks of every route that is on are taken first, sorted, as a seal takes them.
    """
    keys: defaultdict[UUID, list[str]] = defaultdict(list)
    for request_id, key in unchanged:
        keys[request_id].append(key)
    if not keys:
        return
    forced = tx.fetch_all(_Forced, _FORCED, {"ids": list(keys)})
    if not forced:
        return
    on = {route.id: route for route in routes_of(tx, dataset_id) if route.setting("on") == "on"}
    lock_slices(tx, [(route_id, partition_id) for route_id in on])
    for request in forced:
        routes = [on[route_id] for route_id in request.route_ids if route_id in on]
        add_forced(tx, request.id, dataset_id, routes, partition_id, sorted(set(keys[request.id])))
