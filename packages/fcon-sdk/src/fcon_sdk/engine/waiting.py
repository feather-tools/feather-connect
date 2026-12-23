"""What waits for a person on a route of the in-memory engine, as a flow's test sees it (approval-gate)."""

from dataclasses import replace

from fcon_sdk.engine.results import Hold
from fcon_sdk.engine.store import Delivery, RouteId, Store, TakenOut


def holds_of(store: Store, route: RouteId) -> list[Hold]:
    """Every hold waiting on the route: the deletes held as its dataset was read, then what its gate holds, oldest first.

    A delivery that waits whole comes before what was taken out of others.
    """
    whole = [each for delivery in store.deliveries.get(route, []) for each in _whole(store, delivery)]
    taken = [_taken(store, route, each) for each in store.waiting.get(route, [])]
    return [*store.holds.get(route, []), *whole, *taken]


def _whole(store: Store, delivery: Delivery) -> list[Hold]:
    """Each change of a delivery that waits whole, the records its slice would lose included; none for another delivery."""
    if delivery.state != "held":
        return []
    deliveries = store.deliveries[delivery.route]
    later = [
        entry
        for each in deliveries[deliveries.index(delivery) + 1 :]
        if each.state == "waiting" and each.version.partition_key == delivery.version.partition_key
        for block in each.version.blocks
        for entry in block
    ]
    kept = [each.hold for block in delivery.kept or () for each in block.pieces]
    return [replace(each, behind=len(later)) for each in (*kept, *delivery.removed)]


def _taken(store: Store, route: RouteId, waits: TakenOut) -> Hold:
    """A change taken out to wait, with how many later ones of its record or its group wait behind it."""
    group = waits.kept.group
    behind = [
        each
        for each in store.behind.get(route, [])
        if each.entry.key == waits.key or (group is not None and each.group == group)
    ]
    return replace(waits.kept.hold, behind=len(behind))
