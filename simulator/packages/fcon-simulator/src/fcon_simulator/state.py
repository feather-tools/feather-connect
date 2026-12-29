"""What one simulated system holds, in memory and in its state file (design decision 3).

Its entries, what it was sent, its last calls and the events it sent, its mode, its failure
scenarios and whether its flaky calls are on (off: none of them applies), and its seeded random
numbers. Every change is written to the state file (store.py) in the same step, under the
system's lock; a state on a file that holds the system takes up what it held, else it starts from
the starting set, as it also does, saying so in the log, when what the file held no longer fits
the system (saved by an older version of it). The random numbers' place is not kept: they start
again from the seed.

Everything that reads or changes a system goes through its `SystemState`: the system's own routes
(through `served`, `receive` and the rest), the control page and API, and automatic mode. The data
faults (design decision 5) are applied here, as entries are served. Reset brings back the starting
set and the random numbers from a seed, so a run repeats (R13.9). One lock per system.
"""

import json
import logging
import random
import threading
from collections import Counter, deque
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal

from fcon_simulator.background import Background, Job
from fcon_simulator.entries import AlreadyThere, Entry, EntryKind, Making, NotFound, Refusal
from fcon_simulator.scenarios import (
    COMMON_SCENARIOS,
    DELETED_FOR_GOOD,
    DUPLICATES,
    FIELD_ADDED,
    FIELD_REMOVED,
    LATE_ROWS,
    Answer,
    Scenario,
)
from fcon_simulator.store import Saved, Store

if TYPE_CHECKING:
    from fcon_simulator.system import SimulatedSystem

logger = logging.getLogger("fcon_simulator.state")

type Mode = Literal["manual", "automatic"]
type Clock = Callable[[], datetime]

DEFAULT_SEED = 131  # FCON_SIMULATOR_SEED's default: the issue's number
MAX_ENTRIES = 10_000  # entries of one kind a system holds, so automatic mode cannot exhaust memory
MAX_CALLS = 200  # calls kept per system, newest first
MAX_EVENTS = 200  # events sent kept per system, newest first
MAX_HEADER_TEXT = 200  # characters of a header's value a call keeps (design.md, Threats)
SLOW_SECONDS = 5.0  # how long a slow call waits before it is answered
LATE_SECONDS = 30.0  # how long a late row is held back from reads
BURST_SIZE = 50  # changes a round makes while a burst of events is on
ADDED_FIELD = "added_field"  # the field each served entry carries while "field added" is on
ADDED_VALUE = "added by the simulator"


def utc_now() -> datetime:
    """The time now, in UTC: the simulator's clock unless a test gives another."""
    return datetime.now(UTC)


@dataclass(frozen=True)
class Kept:
    """An entry as held: its values, when it last changed, and its revision.

    The revision is a number the state gives each change (an add, a change, a key rewritten),
    one more each time from 1 after a reset, so two changes at the same clock time still differ
    (a version or an ETag).
    """

    values: Entry
    changed_at: datetime
    revision: int


@dataclass(frozen=True)
class Deletion:
    """An entry's key and when it was deleted, for reads of the changes since a time."""

    key: str
    deleted_at: datetime


@dataclass(frozen=True)
class Change:
    """A change to an entry a system serves, as its change listeners get it (an add, change or delete)."""

    kind: str
    key: str
    what: Literal["added", "changed", "deleted"]
    entry: Entry | None  # None for a delete
    at: datetime


@dataclass(frozen=True)
class Call:
    """A call a system answered: when, what was asked, the answer given and the time it took.

    `headers` holds the value of each request header the system names in its `call_headers`
    (cut to MAX_HEADER_TEXT characters, empty when not sent); none for a system that names none.
    """

    at: datetime
    method: str
    path: str
    status: int
    answer: str  # "OK", a failure scenario's label, or the status's phrase
    milliseconds: int
    headers: Mapping[str, str] = field(default_factory=dict[str, str])  # the system's call_headers, as sent


@dataclass(frozen=True)
class Event:
    """An event a system sent (a webhook it pushed): when, what happened, the entry's key, the answer it got."""

    at: datetime
    event: str  # what happened, in the system's words ("price.changed")
    key: str  # the key of the entry it is about
    answer: str  # the receiver's status and phrase ("202 Accepted"), or why it was not sent


@dataclass(frozen=True)
class Mix:
    """Automatic mode's settings: every `interval_seconds`, a round of adds, changes and deletes per kind."""

    interval_seconds: float = 5.0
    adds: int = 1
    changes: int = 1
    deletes: int = 0

    def __post_init__(self) -> None:
        """Refuse an interval or a count out of its range (the Threats of design.md: limits on input)."""
        if not 0.1 <= self.interval_seconds <= 3600:
            raise Refusal(
                f"The interval must be from 0.1 to 3600 seconds, not {self.interval_seconds}.", "interval_seconds"
            )
        for name, count in (("adds", self.adds), ("changes", self.changes), ("deletes", self.deletes)):
            if not 0 <= count <= 1000:
                raise Refusal(f"The {name} per round must be from 0 to 1000, not {count}.", name)


@dataclass(frozen=True)
class Setting:
    """A failure scenario's setting: whether it is on, and for what share of calls (1 to 100 per cent)."""

    on: bool = False
    share: int = 100

    def __post_init__(self) -> None:
        """Refuse a share out of its range."""
        if not 1 <= self.share <= 100:
            raise Refusal(f"The share must be from 1 to 100 per cent of calls, not {self.share}.", "share")


OFF = Setting()  # a scenario's setting in effect while its system's flaky calls are off


class SystemState:
    """One simulated system's state and the only way to read or change it.

    `clock` gives the time entries change at; `slow_seconds`, `late_seconds` and `burst_size` are
    the scenarios' timings, which a test may shorten. `lock` (reentrant) is held by every read and
    change; a plug-in's own step of several reads and changes may hold it too. `change_listeners`
    are called with each `Change` to an entry the system serves, at the time kept with it: the
    place for a system that pushes events (a webhook on a price change, issue 132) to hook in; a
    listener's error is logged and does not undo the change. Listeners are called while the lock
    is held, so they hear the changes in the order made; one that sends something hands it to
    `in_background`, so a slow receiver holds up nothing.
    `reset_listeners` are called after each reset, for what a plug-in keeps of its own.
    """

    def __init__(
        self, system: SimulatedSystem, *, seed: int = DEFAULT_SEED, clock: Clock = utc_now, store: Store | None = None
    ) -> None:
        self.system = system
        self.store = store
        self.default_seed = seed
        self.clock = clock
        self.slow_seconds = SLOW_SECONDS
        self.late_seconds = LATE_SECONDS
        self.burst_size = BURST_SIZE
        self.change_listeners: list[Callable[[Change], None]] = []
        self.reset_listeners: list[Callable[[], None]] = []
        self.lock = threading.RLock()
        self.rng = random.Random(seed)
        self.mode: Mode = "manual"
        self.mix = Mix()
        self.flaky = True  # off: no failure scenario applies, each keeping its setting
        self._made = 0
        self._revisions = 0  # the last revision given
        self._entries: dict[str, dict[str, Kept]] = {}
        self._deleted: dict[str, dict[str, Deletion]] = {}
        self._received: dict[str, dict[str, Entry]] = {}
        self._settings: dict[str, Setting] = {}
        self._calls: deque[Call] = deque(maxlen=MAX_CALLS)
        self._events: deque[Event] = deque(maxlen=MAX_EVENTS)
        self._background = Background(system.name)
        self._kept_values: dict[str, dict[str, object]] = {}
        self._switched_on: Counter[str] = Counter()  # times each scenario was switched on, kept in memory alone
        if store is not None and store.holds(system.name):
            self._take_up_or_start_afresh(store.load(system.name))
        else:
            self.reset()

    # -- reset, mode, scenarios ------------------------------------------

    def reset(self, seed: int | None = None) -> None:
        """Back to the starting set, in manual mode, every scenario off (flaky calls on), nothing sent, no calls, no events.

        Jobs waiting to run in the background are dropped, and each reset listener is called (a
        plug-in forgets what it keeps of its own, such as its sign-ins).

        The random numbers start again from `seed`, or from the seed the app started with.
        """
        with self.lock:
            self.rng = random.Random(self.default_seed if seed is None else seed)
            self.mode = "manual"
            self.mix = Mix()
            self.flaky = True
            self._made = 0
            self._revisions = 0
            self._entries = {kind.name: {} for kind in self.system.serves}
            self._deleted = {kind.name: {} for kind in self.system.serves}
            self._received = {kind.name: {} for kind in self.system.receives}
            self._settings = {scenario.name: Setting() for scenario in self.scenarios}
            self._calls = deque(maxlen=MAX_CALLS)
            self._events = deque(maxlen=MAX_EVENTS)
            self._background.drop_waiting()
            self._kept_values = {}
            with self.changes():
                if self.store is not None:
                    self.store.clear(self.system.name)
                self._load_starting_set()
                self._save_system()
            for listener in self.reset_listeners:
                listener()

    def _load_starting_set(self) -> None:
        """Put the system's starting set in place, each entry changed now."""
        if self.system.starting_set is None:
            return
        starting: dict[str, list[dict[str, object]]] = json.loads(self.system.starting_set.read_text("utf-8"))
        now = self.clock()
        for kind_name, values in starting.items():
            kind = self.served_kind(kind_name)
            for entry in (kind.parse(one) for one in values):
                key = str(entry[kind.key])
                self._entries[kind.name][key] = kept = self._new_kept(entry, now)
                if self.store is not None:
                    self.store.put_entry(self.system.name, kind.name, key, kept)

    def _take_up_or_start_afresh(self, saved: Saved) -> None:
        """Take up what the state file held of the system, or reset it when that no longer fits, saying so once.

        A file saved by an older version of the system (an entry of a shape its kind no longer
        takes, or of a kind it no longer serves) would otherwise stop the simulator, or start it
        with what it serves missing; the system starts from its starting set instead,
        as after a reset, and the other systems' data in the file stays.
        """
        try:
            self._take_up(saved)
        except Refusal as refusal:
            logger.warning(
                "simulator %s: %s's saved data was from an older version of the simulator and was replaced"
                " by its starting set (%s)",
                self.system.name,
                self.system.title,
                refusal,
            )
            self.reset()

    def _take_up(self, saved: Saved) -> None:
        """Take up what the state file held of the system; a scenario it no longer declares is left out.

        The deletions it holds of a system that serves none are dropped, from memory and from the file.

        An entry its kind no longer takes, or of a kind the system no longer serves, is a Refusal
        saying what does not fit.
        """
        undeclared = sorted(saved.entries.keys() - {kind.name for kind in self.system.serves})
        if undeclared:
            raise Refusal(
                f"The state file holds entries of {', '.join(undeclared)}, which {self.system.title} no longer serves."
            )
        self.mode = "automatic" if saved.mode == "automatic" else "manual"
        self.flaky = saved.flaky
        self.mix = Mix(**saved.mix) if saved.mix else Mix()
        self._made = saved.made
        self._revisions = saved.revisions
        for kind in self.system.serves:
            self._entries[kind.name] = {
                key: Kept(self._saved_entry(kind, values), changed_at, revision)
                for key, (values, changed_at, revision) in saved.entries.get(kind.name, {}).items()
            }
            held = saved.deletions.get(kind.name, {}) if self.system.serves_deletions else {}
            self._deleted[kind.name] = {key: Deletion(key, deleted_at) for key, deleted_at in held.items()}
        if saved.deletions and not self.system.serves_deletions and self.store is not None:
            self.store.forget_deletions(self.system.name)  # written before the system kept none
        for kind in self.system.receives:
            held = saved.received.get(kind.name, {})
            self._received[kind.name] = {key: self._saved_entry(kind, values) for key, values in held.items()}
        self._settings = {scenario.name: Setting() for scenario in self.scenarios}
        for name, (on, share) in saved.settings.items():
            if name in self._settings:
                self._settings[name] = Setting(on, share)
        self._kept_values = {name: dict(values) for name, values in saved.kept.items()}
        for call in saved.calls:
            at = datetime.fromisoformat(call["at"])
            headers = {str(name): str(value) for name, value in call.get("headers", {}).items()}
            self._calls.appendleft(
                Call(at, call["method"], call["path"], call["status"], call["answer"], call["milliseconds"], headers)
            )
        for event in saved.events:
            at = datetime.fromisoformat(event["at"])
            self._events.appendleft(Event(at, event["event"], event["key"], event["answer"]))

    def _saved_entry(self, kind: EntryKind, values: Mapping[str, object]) -> Entry:
        """An entry of `kind` as the state file held it, the fields added since filled in, checked again.

        A Refusal naming the kind when it no longer fits.
        """
        filled = values if kind.saved_before is None else {**kind.saved_before(values), **values}
        try:
            return kind.parse(filled)
        except Refusal as refusal:
            raise Refusal(f"an entry of its {kind.name} no longer fits: {refusal}") from None

    def set_mode(self, mode: Mode, mix: Mix | None = None) -> None:
        """Manual or automatic mode, with automatic mode's mix when one is given."""
        with self.lock:
            self.mode = mode
            if mix is not None:
                self.mix = mix
            self._save_system()

    @property
    def scenarios(self) -> tuple[Scenario, ...]:
        """Every failure scenario of the system: the common ones, then its own."""
        return COMMON_SCENARIOS + self.system.scenarios

    def scenario(self, name: str) -> Scenario:
        """The failure scenario called `name`, or NotFound naming them all."""
        for scenario in self.scenarios:
            if scenario.name == name:
                return scenario
        names = ", ".join(scenario.name for scenario in self.scenarios)
        raise NotFound(f"{self.system.title} has no failure scenario {name!r}: its scenarios are {names}.")

    def setting(self, name: str) -> Setting:
        """Whether the scenario called `name` is on, and for what share of calls."""
        with self.lock:
            return self._settings[self.scenario(name).name]

    def set_scenario(self, name: str, setting: Setting) -> None:
        """Switch the scenario called `name` on or off, for a share of calls; on counts as switched on, each time."""
        with self.lock:
            scenario = self.scenario(name).name
            if setting.on:
                self._switched_on[scenario] += 1
            self._put_setting(scenario, setting)

    def set_scenarios(self, settings: Mapping[str, Setting]) -> None:
        """Set several scenarios at once (the page's Save, a share for all), in one step of the state file.

        Only a scenario that was off and is now on counts as switched on: saving the settings again
        switches nothing on.
        """
        with self.lock, self.changes():
            for name, setting in settings.items():
                scenario = self.scenario(name).name
                if setting.on and not self._settings[scenario].on:
                    self._switched_on[scenario] += 1
                self._put_setting(scenario, setting)

    def times_switched_on(self, name: str) -> int:
        """How many times the scenario called `name` was switched on since the state was made (a reset keeps it).

        A plug-in that acts when a scenario is switched on (POS 1's access tokens expired) compares
        it with the count it saw last. It only grows, so a reset cannot make a new count look seen.
        """
        with self.lock:
            return self._switched_on[self.scenario(name).name]

    def _put_setting(self, scenario: str, setting: Setting) -> None:
        """Keep `setting` as the scenario's, in memory and in the state file (the lock is held)."""
        self._settings[scenario] = setting
        if self.store is not None:
            self.store.put_setting(self.system.name, scenario, setting)

    def set_flaky(self, on: bool) -> None:
        """Switch the system's flaky calls on or off: off, no failure scenario applies, each keeping its setting.

        Switched back on, each scenario that is on counts as switched on: it applies again.
        """
        with self.lock:
            if on and not self.flaky:
                self._switched_on.update(scenario for scenario, setting in self._settings.items() if setting.on)
            self.flaky = on
            if self.store is not None:
                self.store.put_flaky(self.system.name, on)

    def in_effect(self, name: str) -> Setting:
        """The scenario called `name`'s setting as it applies now: OFF while the flaky calls are off."""
        with self.lock:
            setting = self.setting(name)
            return setting if self.flaky else OFF

    def hits(self, name: str) -> bool:
        """Whether the scenario called `name` applies to this call: it is in effect, and the call is in its share.

        The share is drawn from the system's seeded random numbers; at 100 per cent nothing is drawn.
        """
        with self.lock:
            setting = self.in_effect(name)
            if not setting.on:
                return False
            return setting.share >= 100 or self.rng.randrange(100) < setting.share

    def answer_for(self, scenario: Scenario) -> Answer | None:
        """How a call is answered while `scenario` is on: the system's own answer to it, or the scenario's."""
        return self.system.answers.get(scenario.name, scenario.answer)

    # -- entries the system serves ---------------------------------------

    def served_kind(self, name: str) -> EntryKind:
        """The kind of entry called `name` the system serves, or NotFound naming those it serves."""
        return _kind_named(name, self.system.serves, self.system.title, "serves")

    def entries(self, kind: str) -> list[Entry]:
        """The entries of `kind` as they are, sorted by key, without any data fault: what the control page shows."""
        with self.lock:
            return [dict(kept.values) for kept in self._sorted(kind)]

    def entry(self, kind: str, key: str) -> Entry:
        """The entry of `kind` whose key is `key`, or NotFound."""
        with self.lock:
            return dict(self._kept(kind, key).values)

    def changed_at(self, kind: str, key: str) -> datetime:
        """When the entry of `kind` whose key is `key` last changed (a version, a change time), or NotFound."""
        with self.lock:
            return self._kept(kind, key).changed_at

    def revision(self, kind: str, key: str) -> int:
        """The revision of the entry of `kind` whose key is `key` (one more at each change), or NotFound."""
        with self.lock:
            return self._kept(kind, key).revision

    def keys(self, kind: str) -> list[str]:
        """The keys of the entries of `kind`, sorted."""
        entry_kind = self.served_kind(kind)
        with self.lock:
            return entry_kind.sorted_keys(self._entries[kind])

    def is_full(self, kind: str) -> bool:
        """Whether `kind` holds as many entries as a system may (MAX_ENTRIES)."""
        self.served_kind(kind)
        with self.lock:
            return len(self._entries[kind]) >= MAX_ENTRIES

    def making(self) -> Making:
        """What a maker sees of the system as it makes an entry: today on its clock, the keys and entries held per kind."""
        with self.lock:
            kinds = [kind.name for kind in self.system.serves]
            return Making(
                self.clock().date(),
                {kind: tuple(self.keys(kind)) for kind in kinds},
                {kind: tuple(self.entries(kind)) for kind in kinds},
            )

    def next_number(self) -> int:
        """The number of the next entry automatic mode makes: 1, 2, ... after each reset."""
        with self.lock:
            self._made += 1
            self._save_system()
            return self._made

    def add(self, kind: str, values: Mapping[str, object]) -> Entry:
        """Add an entry of `kind` with every field; refused when its key is taken or the kind is full."""
        entry_kind = self.served_kind(kind)
        entry = entry_kind.parse(values)
        key = str(entry[entry_kind.key])
        with self.lock:
            held = self._entries[kind]
            if key in held:
                raise AlreadyThere(f"{entry_kind.label} already hold {key!r}.", entry_kind.key)
            if self.is_full(kind):
                raise _full(entry_kind)
            held[key] = kept = self._new_kept(entry, self.clock())
            self._deleted[kind].pop(key, None)
            self._save_entry(kind, key, kept)
            self._tell("added", kind, key, entry, kept.changed_at)
        return dict(entry)

    def change(self, kind: str, key: str, values: Mapping[str, object]) -> Entry:
        """Change the fields `values` give of the entry of `kind` whose key is `key`; the key itself stays.

        The key may be given unchanged: compared as text, as the key is held (a number key parses as a number).
        """
        entry_kind = self.served_kind(kind)
        changes = entry_kind.parse(values, partial=True)
        if str(changes.get(entry_kind.key, key)) != key:
            raise Refusal(f"The {entry_kind.field(entry_kind.key).label} of an entry cannot change.", entry_kind.key)
        with self.lock:
            entry = {**self._kept(kind, key).values, **changes}
            self._entries[kind][key] = kept = self._new_kept(entry, self.clock())
            self._save_entry(kind, key, kept)
            self._tell("changed", kind, key, entry, kept.changed_at)
        return dict(entry)

    def delete(self, kind: str, key: str) -> None:
        """Delete the entry of `kind` whose key is `key`, remembering when, for reads of changes, if the system serves them."""
        with self.lock:
            self._kept(kind, key)
            del self._entries[kind][key]
            deleted_at = self.clock()
            self._note_deletion(kind, Deletion(key, deleted_at))
            self._tell("deleted", kind, key, None, deleted_at)

    def rewrite_key(self, kind: str, key: str, changes: Mapping[str, object]) -> Entry | None:
        """Give the entry of `kind` whose key is `key` the new key and fields `changes` hold (keys rewritten).

        The entry is deleted and added again under its new key, in one step under the lock; when
        the new key is taken, nothing changes and the answer is None.
        """
        entry_kind = self.served_kind(kind)
        with self.lock:
            entry = entry_kind.parse({**self._kept(kind, key).values, **changes})
            new_key = str(entry[entry_kind.key])
            if new_key in self._entries[kind]:
                return None
            now = self.clock()
            del self._entries[kind][key]
            self._entries[kind][new_key] = kept = self._new_kept(entry, now)
            self._deleted[kind].pop(new_key, None)
            with self.changes():
                self._note_deletion(kind, Deletion(key, now))
                self._save_entry(kind, new_key, kept)
            self._tell("deleted", kind, key, None, now)
            self._tell("added", kind, new_key, entry, now)
        return dict(entry)

    def served(self, kind: str, changed_since: datetime | None = None) -> list[Entry]:
        """The entries of `kind` a program reading the system gets, sorted by key, with the data faults on.

        With `changed_since`, only those changed after it. While late rows are on, an entry changed
        less than `late_seconds` ago is held back; it comes later with its earlier change time.
        """
        with self.lock:
            kept = self._sorted(kind)
            if changed_since is not None:
                kept = [one for one in kept if one.changed_at > changed_since]
            entries = self._faulty(kind, kept)
            if self.hits(DUPLICATES):
                entries = [entry for entry in entries for _twice in range(2)]
            return entries

    def served_one(self, kind: str, key: str) -> Entry:
        """The entry of `kind` whose key is `key` as a program reading it alone gets it, or NotFound.

        The data faults apply as to a list (`served`), but for duplicated entries: one entry is
        one. While late rows are on, an entry changed less than `late_seconds` ago is not found,
        as a list holds it back.
        """
        with self.lock:
            served = self._faulty(kind, [self._kept(kind, key)])
            if not served:
                raise _not_found(self.served_kind(kind), key)
            return served[0]

    def _faulty(self, kind: str, kept: list[Kept]) -> list[Entry]:
        """The entries `kept` of `kind` as served with late rows, field added and field removed on (the lock is held)."""
        if self.hits(LATE_ROWS):
            held_back_after = self.clock() - timedelta(seconds=self.late_seconds)
            kept = [one for one in kept if one.changed_at <= held_back_after]
        entries = [dict(one.values) for one in kept]
        if self.hits(FIELD_ADDED):
            entries = [{**entry, ADDED_FIELD: ADDED_VALUE} for entry in entries]
        if self.hits(FIELD_REMOVED):
            removed = _last_field_but_the_key(self.served_kind(kind))
            entries = [{name: value for name, value in entry.items() if name != removed} for entry in entries]
        return entries

    def deletions(self, kind: str, since: datetime) -> list[Deletion]:
        """The entries of `kind` deleted after `since`, sorted by key; none while rows are deleted for good.

        A system that serves no deletions keeps none, so gets none; one that does, the newest MAX_ENTRIES.
        """
        entry_kind = self.served_kind(kind)
        with self.lock:
            if self.hits(DELETED_FOR_GOOD):
                return []
            deleted = self._deleted[kind]
            since_then = (key for key, one in deleted.items() if one.deleted_at > since)
            return [deleted[key] for key in entry_kind.sorted_keys(since_then)]

    def _new_kept(self, entry: Entry, changed_at: datetime) -> Kept:
        """`entry` as held after a change at `changed_at`, with the next revision (the lock is held)."""
        self._revisions += 1
        return Kept(entry, changed_at, self._revisions)

    @contextmanager
    def changes(self) -> Generator[None]:
        """One transaction of the state file, under the lock, for a step of several changes (no file, no transaction).

        Every write made inside, the state's own included, is in the file whole or not at all; it
        may be nested. A plug-in's step of several changes (a document and its items) holds it, so
        a simulator that stops half way leaves none of it in the file. It takes the lock before the
        file's own, the order every step of the kit keeps, so a plug-in cannot take them the other
        way round. Only the file is undone, never what is held in memory, so a step makes every
        check before it enters.
        """
        with self.lock, nullcontext() if self.store is None else self.store.changes():
            yield

    def _save_system(self) -> None:
        """Write the mode, the mix and the count made to the state file."""
        if self.store is not None:
            self.store.put_system(self.system.name, self.mode, self.mix, self._made, self._revisions)

    def _save_entry(self, kind: str, key: str, kept: Kept) -> None:
        """Write an entry as held to the state file, and the last revision given."""
        if self.store is not None:
            with self.store.changes():
                self.store.put_entry(self.system.name, kind, key, kept)
                self._save_system()

    def _note_deletion(self, kind: str, deletion: Deletion) -> None:
        """Note an entry of `kind` just deleted, in memory and in the state file (the lock is held).

        A system that serves no deletions keeps none: the entry is only removed from the file. One
        that serves them keeps the newest MAX_ENTRIES of each kind; the oldest past that are forgotten.
        """
        if not self.system.serves_deletions:
            if self.store is not None:
                self.store.delete_entry(self.system.name, kind, deletion.key)
            return
        deleted = self._deleted[kind]
        deleted.pop(deletion.key, None)  # so the newest is last
        deleted[deletion.key] = deletion
        with self.changes():  # the deletion and the oldest it pushes out are in the file together, or neither
            if self.store is not None:
                self.store.put_deletion(self.system.name, kind, deletion.key, deletion.deleted_at)
            while len(deleted) > MAX_ENTRIES:
                oldest = next(iter(deleted))
                del deleted[oldest]
                if self.store is not None:
                    self.store.forget_deletion(self.system.name, kind, oldest)

    def _kept(self, kind: str, key: str) -> Kept:
        """The entry of `kind` whose key is `key`, as held, or NotFound."""
        entry_kind = self.served_kind(kind)
        kept = self._entries[kind].get(key)
        if kept is None:
            raise _not_found(entry_kind, key)
        return kept

    def _sorted(self, kind: str) -> list[Kept]:
        """The entries of `kind`, as held, sorted by key."""
        entry_kind = self.served_kind(kind)
        held = self._entries[kind]
        return [held[key] for key in entry_kind.sorted_keys(held)]

    def _tell(
        self, what: Literal["added", "changed", "deleted"], kind: str, key: str, entry: Entry | None, at: datetime
    ) -> None:
        """Give each change listener the change just made at `at` (the time kept with it).

        Called while the lock is held, so the listeners hear the changes in the order they were
        made. A listener that fails is logged in one line; the change stays made, and the others
        are told.
        """
        change = Change(kind, key, what, None if entry is None else dict(entry), at)
        for listener in self.change_listeners:
            try:
                listener(change)
            except Exception as error:  # noqa: BLE001 - a plug-in's listener must not undo or stop the change
                logger.warning(
                    "simulator %s: a change listener failed on %s %s: %s", self.system.name, what, key, error
                )

    # -- what the system was sent ----------------------------------------

    def received_kind(self, name: str) -> EntryKind:
        """The kind of entry called `name` the system receives, or NotFound naming those it receives."""
        return _kind_named(name, self.system.receives, self.system.title, "receives")

    def receive(self, kind: str, values: Mapping[str, object]) -> Entry:
        """Keep an entry of `kind` a program sent, in place of one it sent before with the same key."""
        entry_kind = self.received_kind(kind)
        entry = entry_kind.parse(values)
        key = str(entry[entry_kind.key])
        with self.lock:
            held = self._received[kind]
            if key not in held and len(held) >= MAX_ENTRIES:
                raise _full(entry_kind)
            held[key] = entry
            if self.store is not None:
                self.store.put_received(self.system.name, kind, key, entry)
        return dict(entry)

    def forget_received(self, kind: str, key: str) -> None:
        """Forget the entry of `kind` a program sent with the key `key`, if one is held (a sale's line no longer sent)."""
        self.received_kind(kind)
        with self.lock:
            self._received[kind].pop(key, None)
            if self.store is not None:
                self.store.forget_received(self.system.name, kind, key)

    def received(self, kind: str) -> list[Entry]:
        """The entries of `kind` the system was sent, sorted by key."""
        entry_kind = self.received_kind(kind)
        with self.lock:
            held = self._received[kind]
            return [dict(held[key]) for key in entry_kind.sorted_keys(held)]

    # -- calls -----------------------------------------------------------

    def log_call(self, call: Call) -> None:
        """Keep a call the system answered; only the last MAX_CALLS are kept."""
        with self.lock:
            self._calls.appendleft(call)
            if self.store is not None:
                self.store.add_call(self.system.name, call, MAX_CALLS)

    # -- what a module keeps of its own ------------------------------------

    def keep(self, name: str, key: str, value: object) -> None:
        """Keep `value` (JSON) under `key` among what the system's module keeps as `name`, such as its sign-ins.

        Kept in memory and in the state file, so it is there after a restart. A reset forgets it all.
        """
        with self.lock:
            self._kept_values.setdefault(name, {})[key] = value
            if self.store is not None:
                self.store.keep(self.system.name, name, key, value)

    def forget(self, name: str, key: str) -> None:
        """Forget what the module keeps as `name` under `key`."""
        with self.lock:
            self._kept_values.get(name, {}).pop(key, None)
            if self.store is not None:
                self.store.forget(self.system.name, name, key)

    def kept(self, name: str) -> dict[str, object]:
        """What the module keeps as `name`, by key."""
        with self.lock:
            return dict(self._kept_values.get(name, {}))

    def calls(self) -> list[Call]:
        """The calls the system answered, newest first."""
        with self.lock:
            return list(self._calls)

    # -- events the system sent ------------------------------------------

    def log_event(self, event: Event) -> None:
        """Keep an event the system sent (a push and its answer); only the last MAX_EVENTS are kept.

        One logged by a background job handed in before the last reset is not kept: the reset
        cleared the events, and the push it records was for the data from before.
        """
        with self.lock:
            if not self._background.from_before_reset():
                self._events.appendleft(event)
                if self.store is not None:
                    self.store.add_event(self.system.name, event, MAX_EVENTS)

    def events(self) -> list[Event]:
        """The events the system sent, newest first."""
        with self.lock:
            return list(self._events)

    def in_background(self, job: Job) -> bool:
        """Run `job` on the system's background thread, after those waiting (a push to the hub).

        False, and the job never runs, when too many wait already (background.MAX_WAITING).
        """
        return self._background.run(job)


def _kind_named(name: str, kinds: tuple[EntryKind, ...], title: str, verb: str) -> EntryKind:
    """The kind called `name` among `kinds`, or NotFound saying what the system called `title` `verb` instead."""
    for kind in kinds:
        if kind.name == name:
            return kind
    names = ", ".join(kind.name for kind in kinds) or "nothing"
    raise NotFound(f"{title} {verb} no {name!r}: it {verb} {names}.")


def _not_found(kind: EntryKind, key: str) -> NotFound:
    """The answer to a read of the entry of `kind` whose key is `key` when it is not there to serve."""
    return NotFound(f"{kind.label} hold no {key!r}.")


def _full(kind: EntryKind) -> Refusal:
    """The refusal of one more entry of `kind` when MAX_ENTRIES are held already."""
    return Refusal(f"{kind.label} are full: a simulated system holds at most {MAX_ENTRIES} of a kind.")


def _last_field_but_the_key(kind: EntryKind) -> str:
    """The field "field removed" leaves out: the kind's last field that is not its key."""
    return [field.name for field in kind.fields if field.name != kind.key][-1]
