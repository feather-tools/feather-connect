"""Automatic mode (R13.9, design decisions 3 and 5).

Rounds of adds, changes and deletes, and the timer that makes one round per interval while a
system is in automatic mode.

A round applies the system's mix to every kind it serves, drawing from its seeded random numbers,
so the same seed after a reset makes the same rounds. Burst of events and keys rewritten change
what a round does. A kind whose maker refuses (for want of another kind's entries) gets no new or
changed entry that round; its deletes and the other kinds go on (simulator-fixes, design decision 4).
The timers run on the app's event loop, one per system, and stop with the app; a round that fails
is one line in the log, and the timer goes on.
"""

import asyncio
import logging

from fcon_simulator.entries import Entry, EntryKind, Refusal
from fcon_simulator.scenarios import BURST_OF_EVENTS, KEYS_REWRITTEN
from fcon_simulator.state import SystemState

logger = logging.getLogger("fcon_simulator.automatic")


def make_round(state: SystemState) -> None:
    """One round of automatic changes, with the system's mix, to every kind it serves."""
    for kind in state.system.serves:
        _add(state, kind, state.mix.adds)
        _change(state, kind, state.burst_size if state.hits(BURST_OF_EVENTS) else state.mix.changes)
        _delete(state, kind, state.mix.deletes)


def _add(state: SystemState, kind: EntryKind, count: int) -> None:
    """Add `count` new entries of `kind`, until the kind is full; one whose key is taken is left out.

    When its maker refuses (it lacks another kind's entries, such as a product to price), none is
    added this round, and nothing is logged: a round with nothing to make is normal.
    """
    for _ in range(count):
        if state.is_full(kind.name):
            return
        entry = _made(state, kind, state.keys(kind.name))
        if entry is None:
            return
        if str(entry[kind.key]) not in state.keys(kind.name):
            state.add(kind.name, entry)


def _change(state: SystemState, kind: EntryKind, count: int) -> None:
    """Change one field of `count` entries of `kind` drawn at random; while keys are rewritten, the key too.

    An entry whose rewritten key would be one already taken is left as it is. The new values come
    from the kind's maker: when it refuses, none is changed this round, as in `_add`.
    """
    changeable = [field.name for field in kind.fields if field.name != kind.key]
    for _ in range(count):
        keys = state.keys(kind.name)
        if not keys or not changeable:
            return
        key = state.rng.choice(keys)
        made = _made(state, kind, keys)
        if made is None:
            return
        field = state.rng.choice(changeable)
        if state.hits(KEYS_REWRITTEN):
            state.rewrite_key(kind.name, key, {field: made[field], kind.key: made[kind.key]})
        else:
            state.change(kind.name, key, {field: made[field]})


def _made(state: SystemState, kind: EntryKind, keys: list[str]) -> Entry | None:
    """A new entry of `kind` from its maker, numbered next; None when the maker refuses to make one now."""
    try:
        return kind.make(state.rng, state.next_number(), keys, state.making())
    except Refusal:
        return None


def _delete(state: SystemState, kind: EntryKind, count: int) -> None:
    """Delete `count` entries of `kind` drawn at random, while there are any."""
    for _ in range(count):
        keys = state.keys(kind.name)
        if not keys:
            return
        state.delete(kind.name, state.rng.choice(keys))


async def _tick(state: SystemState) -> None:
    """Make a round every interval, until cancelled; a round that fails is logged, and the next one comes."""
    while True:
        await asyncio.sleep(state.mix.interval_seconds)
        try:
            make_round(state)
        except Exception as error:  # noqa: BLE001 - a plug-in's mistake must not stop automatic mode unseen
            logger.warning("simulator %s: a round of automatic mode failed: %s", state.system.name, error)


class AutomaticTimers:
    """The running timers of the systems in automatic mode, one per system, on the app's event loop."""

    def __init__(self) -> None:
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def start(self, state: SystemState) -> None:
        """Start the system's timer at its interval, in place of the one it had."""
        self.stop(state.system.name)
        self._tasks[state.system.name] = asyncio.get_running_loop().create_task(_tick(state))

    def running(self) -> list[str]:
        """The names of the systems whose timer runs."""
        return list(self._tasks)

    def stop(self, name: str) -> None:
        """Stop the timer of the system called `name`, if it has one."""
        task = self._tasks.pop(name, None)
        if task is not None:
            task.cancel()

    async def stop_all(self) -> None:
        """Stop every timer and wait until they have stopped: the app is stopping."""
        tasks = list(self._tasks.values())
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
