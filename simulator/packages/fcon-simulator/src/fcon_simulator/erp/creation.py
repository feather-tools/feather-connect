"""When each of ERP 1's products and prices was made, so it can say its creation day (issue 124, design 3b and 3i).

The simulator's state keeps when an entry last changed, not when it was made. `listen(state)`
keeps, once per state, the time each one is added (a key rewritten adds it again) among what
the ERP module keeps, so it is in the state file too, and forgets it when it is deleted.
Those already held when it starts listening, and those a reset puts back, are taken as made
when they last changed. `created_at` gives it, or, for one with none kept, its change time.
"""

import weakref
from datetime import datetime

from fcon_simulator.erp.kinds import PRICES, PRODUCTS
from fcon_simulator.kit import Change, SystemState

# The name each kind's creation times are kept under, by key.
CREATED = {PRICES.name: "price-created", PRODUCTS.name: "product-created"}
_LISTENING: weakref.WeakSet[SystemState] = weakref.WeakSet()  # the states already listened to


def listen(state: SystemState) -> None:
    """Keep the time each product and price of `state` is added, from now on; once per state."""
    if state in _LISTENING:
        return
    _LISTENING.add(state)
    state.change_listeners.append(lambda change: _note(state, change))
    state.reset_listeners.append(lambda: _note_held(state))
    _note_held(state)


def _note_held(state: SystemState) -> None:
    """Take each one held with no creation time kept as made when it last changed."""
    with state.lock:
        for kind, name in CREATED.items():
            kept = state.kept(name)
            for key in state.keys(kind):
                if key not in kept:
                    state.keep(name, key, state.changed_at(kind, key).isoformat())


def _note(state: SystemState, change: Change) -> None:
    """Keep a product's or a price's creation time when it is added; forget it when it is deleted."""
    name = CREATED.get(change.kind)
    if name is None:
        return
    if change.what == "added":
        state.keep(name, change.key, change.at.isoformat())
    elif change.what == "deleted":
        state.forget(name, change.key)


def created_at(state: SystemState, kind: str, key: str, changed_at: datetime) -> datetime:
    """When the entry of `kind` whose key is `key` was made: as kept for a product or a price, else `changed_at`."""
    kept = state.kept(CREATED[kind]).get(key) if kind in CREATED else None
    return datetime.fromisoformat(kept) if isinstance(kept, str) else changed_at
