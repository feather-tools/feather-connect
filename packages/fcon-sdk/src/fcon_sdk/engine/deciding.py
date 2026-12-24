"""Approving or rejecting what waits on a route of the in-memory engine, as an approver does on the server (approval-gate).

What is approved goes with the next run, as it was kept: a delivery that waited whole in its own
turn, changes taken out of one in a delivery of their own, right after the one they came from.
What is rejected never goes: a whole delivery is skipped, a change's record is set aside with the
reason, in the next run's result. Then what waited behind goes next too, the newest change of each
record, through the route's transforms and its gate; the older ones are replaced by it.
"""

from collections.abc import Collection, Iterable, Sequence
from itertools import batched

from fcon_sdk.engine.results import SetAside
from fcon_sdk.engine.store import Behind, Delivery, Entry, KeptBlock, RouteId, Store, TakenOut
from fcon_sdk.errors import FlowCodeError


def approve(store: Store, route: RouteId, keys: Collection[str], block_size: int) -> None:
    """Lets go what waits on the route of the records `keys`, all of it when none is given.

    Raises `FlowCodeError` for a key nothing waits of, and for part of a delivery that waits whole.
    """
    whole, taken = _decided(store, route, keys)
    for delivery in whole:
        delivery.state, delivery.reason = "waiting", None
        delivery.tries = delivery.crashes = 0
    for origin, changes in _by_origin(taken):
        kept = tuple(
            KeptBlock(tuple(each.kept for each in block)) for block in batched(changes, block_size, strict=False)
        )
        _release(store, origin, kept=kept)
    _let_go_behind(store, route, block_size)


def reject(store: Store, route: RouteId, keys: Collection[str], reason: str, block_size: int) -> None:
    """Never sends what waits on the route of the records `keys`, all of it when none is given, for the reason.

    Raises `FlowCodeError` as `approve` does, and for no reason.
    """
    if not reason.strip():
        raise FlowCodeError(
            "reason-needed", f"route {route[1]}", "a rejection needs a reason", 'Say why: reason="mistyped".'
        )
    whole, taken = _decided(store, route, keys)
    for delivery in whole:
        delivery.state, delivery.reason = "skipped", reason
    rejected = store.rejected.setdefault(route, [])
    rejected += [SetAside(key, reason, route[1]) for key in dict.fromkeys(each.key for each in taken)]
    _let_go_behind(store, route, block_size)


def _decided(store: Store, route: RouteId, keys: Collection[str]) -> tuple[list[Delivery], list[TakenOut]]:
    """The deliveries waiting whole and the changes taken out that a decision about `keys` is about; those changes wait no more."""
    waiting = store.waiting.get(route, [])
    whole = [each for each in store.deliveries.get(route, []) if each.state == "held"]
    if keys:
        whole = [each for each in whole if not each.keys.isdisjoint(keys)]
    taken = [each for each in waiting if not keys or each.key in keys]
    found = {each.key for each in taken}.union(*(each.keys for each in whole))
    if not (whole or taken) or set(keys) - found:
        raise _nothing_waits(store, route, sorted(set(keys) - found))
    if keys and found - set(keys):
        raise FlowCodeError(
            "waits-whole",
            f"route {route[1]}",
            "a delivery that waits as a whole is decided as a whole",
            "Give no key, or the keys of all its changes.",
        )
    store.waiting[route] = [each for each in waiting if keys and each.key not in keys]
    return whole, taken


def _nothing_waits(store: Store, route: RouteId, keys: Sequence[str]) -> FlowCodeError:
    """The refusal of a decision about records nothing waits of, or of any when none was named."""
    where, read = f"route {route[1]}", {each.key for each in store.holds.get(route, [])}
    if read and read.issuperset(keys):
        return FlowCodeError(
            "held-when-read",
            where,
            "the deletes were held as the dataset was read, over its delete_cap, so no route has them yet",
            "Give the dataset's Full() a larger delete_cap to have them reach the route.",
        )
    what = f"no change of {', '.join(keys)} waits for approval" if keys else "nothing waits for approval"
    return FlowCodeError("nothing-waits", where, what, "Run the flow first; result.holds(route) lists what waits.")


def _by_origin(taken: Iterable[TakenOut]) -> list[tuple[Delivery, list[TakenOut]]]:
    """The changes by the delivery each was taken out of, in the order they were."""
    by_id: dict[str, tuple[Delivery, list[TakenOut]]] = {}
    for each in taken:
        by_id.setdefault(each.of.id, (each.of, []))[1].append(each)
    return list(by_id.values())


def _release(
    store: Store,
    origin: Delivery,
    *,
    blocks: tuple[tuple[Entry, ...], ...] = (),
    kept: tuple[KeptBlock, ...] | None = None,
) -> None:
    """Makes a delivery of what was taken out of `origin`, in its place among its slice's: after it and what was released of it before."""
    released = Delivery(
        store.new_id("delivery"),
        store.tenant,
        origin.route,
        origin.version,
        kind="changes",
        blocks=blocks,
        kept=kept,
        released_from=origin.id,
    )
    deliveries = store.deliveries[origin.route]
    before = [at for at, each in enumerate(deliveries) if origin.id in (each.id, each.released_from)]
    deliveries.insert(before[-1] + 1, released)


def _let_go_behind(store: Store, route: RouteId, block_size: int) -> None:
    """Releases the newest change of each record that nothing in front of holds back any more; older ones of it are replaced."""
    waiting = store.waiting[route]
    behind = store.behind.get(route, [])
    keys = {each.key for each in waiting}
    groups = {(each.slice_key, each.kept.group) for each in waiting}
    blocked = keys | {each.entry.key for each in behind if (each.slice_key, each.group) in groups and each.group}
    store.behind[route] = [each for each in behind if each.entry.key in blocked]
    newest = {each.entry.key: each for each in behind if each.entry.key not in blocked}
    by_id: dict[str, list[Behind]] = {}
    for each in newest.values():
        by_id.setdefault(each.of.id, []).append(each)
    for changes in by_id.values():
        entries = [each.entry for each in changes]
        _release(store, changes[0].of, blocks=tuple(batched(entries, block_size, strict=False)))
