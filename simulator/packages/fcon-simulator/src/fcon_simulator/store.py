"""Where each simulated system's state is kept: one SQLite file (design decision 3).

Each system's state works in memory and writes every change here in the same step, under its
lock, so the file always holds what the control page shows; a new state on the same file takes up
what the last one held (`load`). One file holds every running system, each by its name. Python's
own `sqlite3`: no dependency and no service. The file opens in exclusive locking mode, so a second
simulator on it is refused; one of an earlier schema version is brought up to this one (MIGRATIONS), and one of a later
version, or not a database, is refused.
Every value goes in as a bound parameter. `:memory:` keeps nothing on disk (tests).
"""

import json
import sqlite3
import threading
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

from fcon_simulator.problems import Problem

if TYPE_CHECKING:
    from fcon_simulator.state import Call, Event, Kept, Mix, Setting

SCHEMA_VERSION = 3  # PRAGMA user_version of a file this simulator writes (3: the flaky calls switch)

SCHEMA = """
CREATE TABLE system (
    system TEXT PRIMARY KEY, mode TEXT NOT NULL, mix TEXT NOT NULL, made INTEGER NOT NULL, revisions INTEGER NOT NULL,
    flaky INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE entry (
    system TEXT NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, changed_at TEXT NOT NULL,
    revision INTEGER NOT NULL,
    PRIMARY KEY (system, kind, key)
);
CREATE TABLE deletion (
    system TEXT NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL, deleted_at TEXT NOT NULL,
    PRIMARY KEY (system, kind, key)
);
CREATE TABLE received (
    system TEXT NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
    PRIMARY KEY (system, kind, key)
);
CREATE TABLE setting (
    system TEXT NOT NULL, scenario TEXT NOT NULL, is_on INTEGER NOT NULL, share INTEGER NOT NULL,
    PRIMARY KEY (system, scenario)
);
CREATE TABLE call (
    system TEXT NOT NULL, number INTEGER NOT NULL, value TEXT NOT NULL,
    PRIMARY KEY (system, number)
);
CREATE TABLE event (
    system TEXT NOT NULL, number INTEGER NOT NULL, value TEXT NOT NULL,
    PRIMARY KEY (system, number)
);
CREATE TABLE kept (
    system TEXT NOT NULL, name TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
    PRIMARY KEY (system, name, key)
);
"""
# What a file of an earlier version needs to become this version, by that version: only additions.
MIGRATIONS = {
    2: "ALTER TABLE system ADD COLUMN flaky INTEGER NOT NULL DEFAULT 1",  # flaky calls on, as before
}
TABLES = ("system", "entry", "deletion", "received", "setting", "call", "event", "kept")

type Row = dict[str, Any]


class StoreError(Problem):
    """A state file the simulator cannot start with: what is wrong, and what to do."""


@dataclass
class Saved:
    """What the file holds of one system, as written: the state turns it back into its own types."""

    mode: str = "manual"
    flaky: bool = True
    mix: Row = field(default_factory=dict[str, Any])
    made: int = 0
    revisions: int = 0
    entries: dict[str, dict[str, tuple[Row, datetime, int]]] = field(default_factory=dict[str, Any])
    deletions: dict[str, dict[str, datetime]] = field(default_factory=dict[str, Any])
    received: dict[str, dict[str, Row]] = field(default_factory=dict[str, Any])
    settings: dict[str, tuple[bool, int]] = field(default_factory=dict[str, Any])
    calls: list[Row] = field(default_factory=list[Row])  # oldest first
    events: list[Row] = field(default_factory=list[Row])  # oldest first
    kept: dict[str, dict[str, object]] = field(default_factory=dict[str, Any])


class Store:
    """One SQLite file holding the state of every running simulated system.

    Every write goes through `changes()`, a transaction: what a change of several writes does is
    in the file whole or not at all. One connection, used under one lock by every system.
    """

    def __init__(self, path: str) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._depth = 0
        try:
            self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        except sqlite3.Error as error:
            raise _unusable(path, error) from None
        try:
            self._open()
        except BaseException:
            self._db.close()
            raise

    def _open(self) -> None:
        """Take the file for this simulator alone and check, or write, its schema."""
        try:
            self._db.execute("PRAGMA locking_mode = EXCLUSIVE")
            self._db.execute("BEGIN EXCLUSIVE")  # the lock is held from here until the store closes
            version = cast(int, self._db.execute("PRAGMA user_version").fetchone()[0])
            if version == 0:
                for statement in SCHEMA.split(";"):
                    self._db.execute(statement)
                self._db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            elif version in MIGRATIONS:
                version = self._migrate(version)
            self._db.execute("COMMIT")
        except sqlite3.Error as error:
            if "locked" in str(error):
                raise StoreError(
                    f"The state file {self.path} is in use by another simulator.",
                    "Stop the other simulator, or give this one a file of its own in FCON_SIMULATOR_DATABASE.",
                ) from None
            raise _unusable(self.path, error) from None
        if version not in (0, SCHEMA_VERSION):
            raise StoreError(
                f"The state file {self.path} is of version {version}; this simulator writes version {SCHEMA_VERSION}.",
                "Delete the file (the simulator starts again from each system's starting set), or name another.",
            )

    def _migrate(self, version: int) -> int:
        """Bring a file of the earlier `version` up to SCHEMA_VERSION, a step at a time; the version it is now."""
        while version in MIGRATIONS:
            self._db.execute(MIGRATIONS[version])
            version += 1
            self._db.execute(f"PRAGMA user_version = {version}")
        return version

    def close(self) -> None:
        """Close the file: another simulator may then open it."""
        with self._lock:
            self._db.close()

    @contextmanager
    def changes(self) -> Generator[None]:
        """A transaction: the writes made inside are in the file whole, or not at all; may be nested."""
        with self._lock:
            if self._depth == 0:
                self._db.execute("BEGIN")
            self._depth += 1
            try:
                yield
            except BaseException:
                self._depth -= 1
                if self._depth == 0:
                    self._db.execute("ROLLBACK")
                raise
            self._depth -= 1
            if self._depth == 0:
                self._db.execute("COMMIT")

    def _write(self, sql: str, *parameters: object) -> None:
        """One write, inside a transaction (one of its own when none is open)."""
        with self.changes():
            self._db.execute(sql, parameters)

    # -- one system ---------------------------------------------------------------

    def holds(self, system: str) -> bool:
        """Whether the file holds the state of the system called `system`."""
        with self._lock:
            return self._db.execute("SELECT 1 FROM system WHERE system = ?", (system,)).fetchone() is not None

    def clear(self, system: str) -> None:
        """Forget everything the file holds of `system`."""
        with self.changes():
            for table in TABLES:
                self._db.execute(f"DELETE FROM {table} WHERE system = ?", (system,))  # noqa: S608 - names from TABLES

    def put_system(self, system: str, mode: str, mix: Mix, made: int, revisions: int) -> None:
        """The system's mode, automatic mode's mix, the count of entries made and the last revision given.

        Whether its flaky calls are on is left as it is (put_flaky); a new system's are on.
        """
        value = json.dumps(
            {"interval_seconds": mix.interval_seconds, "adds": mix.adds, "changes": mix.changes, "deletes": mix.deletes}
        )
        self._write(
            "INSERT INTO system (system, mode, mix, made, revisions) VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT (system) DO UPDATE SET"
            " mode = excluded.mode, mix = excluded.mix, made = excluded.made, revisions = excluded.revisions",
            system,
            mode,
            value,
            made,
            revisions,
        )

    def put_flaky(self, system: str, on: bool) -> None:
        """Whether the system's flaky calls are on: off, no failure scenario applies to it."""
        self._write("UPDATE system SET flaky = ? WHERE system = ?", on, system)

    def put_entry(self, system: str, kind: str, key: str, kept: Kept) -> None:
        """An entry the system serves, as held now (its values, change time and revision); no longer a deletion."""
        with self.changes():
            self._db.execute(
                "INSERT OR REPLACE INTO entry VALUES (?, ?, ?, ?, ?, ?)",
                (system, kind, key, json.dumps(dict(kept.values)), kept.changed_at.isoformat(), kept.revision),
            )
            self._db.execute("DELETE FROM deletion WHERE system = ? AND kind = ? AND key = ?", (system, kind, key))

    def put_deletion(self, system: str, kind: str, key: str, deleted_at: datetime) -> None:
        """An entry deleted, and when: it is no longer served."""
        with self.changes():
            self._db.execute("DELETE FROM entry WHERE system = ? AND kind = ? AND key = ?", (system, kind, key))
            self._db.execute(
                "INSERT OR REPLACE INTO deletion VALUES (?, ?, ?, ?)", (system, kind, key, deleted_at.isoformat())
            )

    def delete_entry(self, system: str, kind: str, key: str) -> None:
        """An entry deleted from a system that keeps no deletions: it is no longer served, and no deletion is kept."""
        self._write("DELETE FROM entry WHERE system = ? AND kind = ? AND key = ?", system, kind, key)

    def forget_deletion(self, system: str, kind: str, key: str) -> None:
        """Forget that an entry was deleted: the oldest past the limit a system keeps."""
        self._write("DELETE FROM deletion WHERE system = ? AND kind = ? AND key = ?", system, kind, key)

    def forget_deletions(self, system: str) -> None:
        """Forget every deletion of `system`: one that keeps none."""
        self._write("DELETE FROM deletion WHERE system = ?", system)

    def put_received(self, system: str, kind: str, key: str, values: Mapping[str, object]) -> None:
        """An entry the system was sent, in place of one sent before with the same key."""
        self._write("INSERT OR REPLACE INTO received VALUES (?, ?, ?, ?)", system, kind, key, json.dumps(dict(values)))

    def forget_received(self, system: str, kind: str, key: str) -> None:
        """Forget an entry the system was sent."""
        self._write("DELETE FROM received WHERE system = ? AND kind = ? AND key = ?", system, kind, key)

    def put_setting(self, system: str, scenario: str, setting: Setting) -> None:
        """Whether a failure scenario is on, and for what share of calls."""
        self._write("INSERT OR REPLACE INTO setting VALUES (?, ?, ?, ?)", system, scenario, setting.on, setting.share)

    def add_call(self, system: str, call: Call, keep: int) -> None:
        """A call the system answered; only the last `keep` are kept."""
        value = json.dumps(
            {
                "at": call.at.isoformat(),
                "method": call.method,
                "path": call.path,
                "status": call.status,
                "answer": call.answer,
                "milliseconds": call.milliseconds,
                "headers": dict(call.headers),
            }
        )
        self._add_numbered("call", system, value, keep)

    def add_event(self, system: str, event: Event, keep: int) -> None:
        """An event the system sent and the answer it got; only the last `keep` are kept."""
        value = json.dumps({"at": event.at.isoformat(), "event": event.event, "key": event.key, "answer": event.answer})
        self._add_numbered("event", system, value, keep)

    def _add_numbered(self, table: str, system: str, value: str, keep: int) -> None:
        """Add `value` to `table` (call or event) as the system's newest; only the last `keep` are kept."""
        with self.changes():
            last = cast(
                int,
                self._db.execute(
                    f"SELECT coalesce(max(number), 0) FROM {table} WHERE system = ?",  # noqa: S608 - call or event
                    (system,),
                ).fetchone()[0],
            )
            self._db.execute(f"INSERT INTO {table} VALUES (?, ?, ?)", (system, last + 1, value))  # noqa: S608
            self._db.execute(f"DELETE FROM {table} WHERE system = ? AND number <= ?", (system, last + 1 - keep))  # noqa: S608

    def keep(self, system: str, name: str, key: str, value: object) -> None:
        """A value of a module's own (`name`: what it keeps, such as its sign-ins), under `key`."""
        self._write("INSERT OR REPLACE INTO kept VALUES (?, ?, ?, ?)", system, name, key, json.dumps(value))

    def forget(self, system: str, name: str, key: str) -> None:
        """Forget a module's value kept under `key`."""
        self._write("DELETE FROM kept WHERE system = ? AND name = ? AND key = ?", system, name, key)

    def load(self, system: str) -> Saved:
        """Everything the file holds of `system`."""
        saved = Saved()
        with self._lock:
            row = self._db.execute(
                "SELECT mode, mix, made, revisions, flaky FROM system WHERE system = ?", (system,)
            ).fetchone()
            if row is not None:
                saved.mode, saved.mix, saved.made, saved.revisions = row[0], json.loads(row[1]), row[2], row[3]
                saved.flaky = bool(row[4])
            select = "SELECT kind, key, value, changed_at, revision FROM entry"
            for kind, key, value, changed_at, revision in self._rows(select, system):
                saved.entries.setdefault(kind, {})[key] = (
                    json.loads(value),
                    datetime.fromisoformat(changed_at),
                    revision,
                )
            for kind, key, deleted_at in self._rows("SELECT kind, key, deleted_at FROM deletion", system):
                saved.deletions.setdefault(kind, {})[key] = datetime.fromisoformat(deleted_at)
            for kind, key, value in self._rows("SELECT kind, key, value FROM received", system):
                saved.received.setdefault(kind, {})[key] = json.loads(value)
            for scenario, is_on, share in self._rows("SELECT scenario, is_on, share FROM setting", system):
                saved.settings[scenario] = (bool(is_on), share)
            saved.calls = [json.loads(value) for (value,) in self._rows("SELECT value FROM call", system, "number")]
            saved.events = [json.loads(value) for (value,) in self._rows("SELECT value FROM event", system, "number")]
            for name, key, value in self._rows("SELECT name, key, value FROM kept", system):
                saved.kept.setdefault(name, {})[key] = json.loads(value)
        return saved

    def _rows(self, select: str, system: str, order: str = "rowid") -> list[Any]:
        """The rows `select` reads of `system`, in `order`."""
        sql = f"{select} WHERE system = ? ORDER BY {order}"
        return self._db.execute(sql, (system,)).fetchall()


def _unusable(path: str, error: sqlite3.Error) -> StoreError:
    """The refusal of a file SQLite cannot open or read."""
    return StoreError(
        f"The state file {path} cannot be used: {error}.",
        "Name a file the simulator can write in FCON_SIMULATOR_DATABASE, or delete this one.",
    )
