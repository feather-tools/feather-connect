"""When each of ERP 1's prices was made, so its condition record can say its creation day (issue 124, design 3b).

The simulator's state keeps when an entry last changed, not when it was made. `listen(state)`
keeps, once per state, the time each price is added (a key rewritten adds it again) among what
the ERP module keeps, so it is in the state file too, and forgets it when the price is deleted.
The prices already held when it starts listening, and those a reset puts back, are taken as made
when they last changed. `created_at` gives it, or, for a price with none kept, its change time.
"""

import weakref
from datetime import datetime

from fcon_simulator.erp.kinds import PRICES
from fcon_simulator.kit import Change, SystemState

CREATED = "price-created"  # the name the creation times are kept under, by condition record
_LISTENING: weakref.WeakSet[SystemState] = weakref.WeakSet()  # the states already listened to


def listen(state: SystemState) -> None:
    """Keep the time each price of `state` is added, from now on; once per state."""
    if state in _LISTENING:
        return
    _LISTENING.add(state)
    state.change_listeners.append(lambda change: _note(state, change))
    state.reset_listeners.append(lambda: _note_held(state))
    _note_held(state)


def _note_held(state: SystemState) -> None:
    """Take each price held with no creation time kept as made when it last changed."""
    with state.lock:
        kept = state.kept(CREATED)
        for key in state.keys(PRICES.name):
            if key not in kept:
                state.keep(CREATED, key, state.changed_at(PRICES.name, key).isoformat())


def _note(state: SystemState, change: Change) -> None:
    """Keep a price's creation time when it is added; forget it when it is deleted."""
    if change.kind != PRICES.name:
        return
    if change.what == "added":
        state.keep(CREATED, change.key, change.at.isoformat())
    elif change.what == "deleted":
        state.forget(CREATED, change.key)


def created_at(state: SystemState, kind: str, key: str, changed_at: datetime) -> datetime:
    """When the entry of `kind` whose key is `key` was made: as kept for a price, else `changed_at`."""
    kept = state.kept(CREATED).get(key) if kind == PRICES.name else None
    return datetime.fromisoformat(kept) if isinstance(kept, str) else changed_at
