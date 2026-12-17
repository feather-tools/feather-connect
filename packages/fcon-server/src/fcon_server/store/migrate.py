"""The upgrade runner (design point 2): applies the plain SQL files in `migrations/`, forwards only.

Each file is recorded in `fcon.migration` with its checksum. The runner returns facts; the
command line words them.

- Every file not recorded is waiting, applied in name order, even one older
  than the newest applied (expand-only files do not depend on their order).
- A recorded file whose checksum differs is changed: the upgrade applies
  nothing. A recorded name with no file is newer than this version.
- One upgrade at a time: a session advisory lock on a connection of its own.
- Each file runs in its own transaction, with `fcon.now` set from the clock,
  unless its first line is `-- fcon: no-transaction`: such a file holds one
  statement, since Postgres runs several sent together in one transaction.
- Then the audit log's months, through 24 ahead of the clock's (UTC), and
  the days of each table split by day (record blocks, delivery answers, the
  inbox), through 90 ahead of the clock's (UTC; ADR 0023), and the empty days before the clock's
  day dropped: retention empties a day it no longer needs, the owner drops it (ADR 0039).
- Then the rights (design point 17): an app user other than the owner reads
  and writes every `fcon` table, only reads and adds to `fcon.audit` and its
  months, and empties the days of the tables split by day, never a whole
  table (retention, ADR 0039).
"""

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import psycopg
from psycopg import sql

from fcon_server.store.clock import Clock

MIGRATIONS = Path(__file__).parent / "migrations"
NO_TRANSACTION = "-- fcon: no-transaction"
ACTOR = "system:migration"
MONTHS_AHEAD = 24
RECORD_DAYS_AHEAD = 90  # stored-versions, design decision 4
# The tables split by day, whose days the upgrade makes ahead and readiness checks (ADR 0023).
DAILY_TABLES = ("record_block", "delivery_answer", "inbox_event")
# A literal, a quoted name or a comment: a `;` inside one ends no statement.
_NOISE = re.compile(r"""'(?:[^']|'')*'|"(?:[^"]|"")*"|--[^\n]*|/\*.*?\*/|\$(\w*)\$.*?\$\1\$""", re.DOTALL)
LOCK_KEY = 0x66636F6E_6462  # "fcondb": the one upgrade at a time
_OPTIONS = "-c TimeZone=UTC -c application_name=fcon-migration"
# The days of a table split by day (`parent`, its full name), each named `<table>_YYYYMMDD`, oldest first.
DAYS_OF = """
    SELECT child.relname AS name FROM pg_catalog.pg_inherits AS link
    JOIN pg_catalog.pg_class AS child ON child.oid = link.inhrelid
    WHERE link.inhparent = %(parent)s::regclass
    ORDER BY child.relname
"""

type Connection = psycopg.Connection[tuple[object, ...]]


def checksum(text: str) -> str:
    r"""SHA-256 of the text with its line endings made `\n`, so a Windows checkout and a Linux one agree."""
    return hashlib.sha256(text.replace("\r\n", "\n").encode()).hexdigest()


@dataclass(frozen=True)
class Migration:
    """One upgrade file: its name and its text."""

    name: str
    text: str

    @property
    def in_transaction(self) -> bool:
        """Whether the file runs in a transaction: not when its first line is `-- fcon: no-transaction`."""
        return self.text.split("\n", 1)[0].strip() != NO_TRANSACTION

    @property
    def statements(self) -> int:
        """How many statements the file holds, comments and literals aside."""
        code = _NOISE.sub(" ", self.text)
        return sum(1 for part in code.split(";") if part.strip())


def read_migrations(directory: Path = MIGRATIONS) -> tuple[Migration, ...]:
    r"""Reads the upgrade files in `directory`, in name order.

    Their line endings are made `\n` and any byte order mark an editor saved is left out.
    """
    paths = sorted(directory.glob("*.sql"), key=lambda path: path.name)
    return tuple(Migration(path.name, path.read_bytes().decode("utf-8-sig").replace("\r\n", "\n")) for path in paths)


@dataclass(frozen=True)
class Ran:
    """A recorded upgrade and when it ran."""

    name: str
    created_at: datetime


@dataclass(frozen=True)
class MigrationStatus:
    """What has run and what waits, each list in name order.

    `applied` and `changed` ran; `changed` no longer matches its file; `waiting` has not run;
    `newer` ran but has no file in this version.
    """

    applied: tuple[Ran, ...]
    waiting: tuple[str, ...]
    newer: tuple[str, ...]
    changed: tuple[Ran, ...]


@dataclass(frozen=True)
class UpgradeResult:
    """What one upgrade did.

    The files it applied, or, when a file changed since it ran, those files and nothing applied.
    """

    applied: tuple[str, ...]
    changed: tuple[str, ...] = ()


def _connect(url: str) -> Connection:
    """Opens a connection of the runner's own: autocommit, in UTC, named `fcon-migration`."""
    return psycopg.connect(url, autocommit=True, options=_OPTIONS)


def _records(connection: Connection) -> dict[str, tuple[str, datetime]]:
    """The recorded upgrades by name, each with its checksum and when it ran; none on a new database."""
    row = connection.execute("SELECT to_regclass('fcon.migration') IS NOT NULL").fetchone()
    if row is None or not row[0]:  # a new database: nothing ran yet
        return {}
    rows = connection.execute("SELECT name, checksum, created_at FROM fcon.migration").fetchall()
    return {
        str(name): (str(digest), created_at) for name, digest, created_at in rows if isinstance(created_at, datetime)
    }


def read_status(connection: Connection, migrations: tuple[Migration, ...]) -> MigrationStatus:
    """Compares the recorded upgrades with the files: what ran, what waits, what changed, what is newer."""
    records = _records(connection)
    files = {migration.name: migration for migration in migrations}
    applied: list[Ran] = []
    changed: list[Ran] = []
    for name, (digest, created_at) in sorted(records.items()):
        if name in files:
            (applied if checksum(files[name].text) == digest else changed).append(Ran(name, created_at))
    return MigrationStatus(
        applied=tuple(applied),
        waiting=tuple(name for name in files if name not in records),
        newer=tuple(name for name in sorted(records) if name not in files),
        changed=tuple(changed),
    )


def migration_status(url: str, directory: Path = MIGRATIONS) -> MigrationStatus:
    """What has run and what waits; changes nothing."""
    with _connect(url) as connection:
        return read_status(connection, read_migrations(directory))


def _lock(connection: Connection, on_wait: Callable[[], None]) -> None:
    """Takes the one-upgrade-at-a-time lock for the session, calling `on_wait` first if another holds it."""
    row = connection.execute("SELECT pg_try_advisory_lock(%s)", [LOCK_KEY]).fetchone()
    if row is None or not row[0]:
        on_wait()
        connection.execute("SELECT pg_advisory_lock(%s)", [LOCK_KEY])


def _apply(connection: Connection, migration: Migration, now: datetime) -> None:
    """Runs one upgrade file with `fcon.now` set to `now`, and records it in `fcon.migration`.

    A file marked `-- fcon: no-transaction` runs outside a transaction; its record is then written
    after it, in a transaction of its own.
    """

    def record() -> None:
        """Writes the file's name and checksum to `fcon.migration`."""
        connection.execute(
            "INSERT INTO fcon.migration (name, checksum, created_at, created_by) VALUES (%s, %s, %s, %s)",
            [migration.name, checksum(migration.text), now, ACTOR],
        )

    if migration.in_transaction:
        with connection.transaction():
            connection.execute("SELECT set_config('fcon.now', %s, true)", [now.isoformat()])
            connection.execute(migration.text.encode())
            record()
        return
    connection.execute("SELECT set_config('fcon.now', %s, false)", [now.isoformat()])
    connection.execute(migration.text.encode())
    with connection.transaction():
        record()


def _next_month(month: date) -> date:
    """The first day of the month after the one `month` falls in."""
    return date(month.year + month.month // 12, month.month % 12 + 1, 1)


def audit_months(now: datetime) -> tuple[date, ...]:
    """The first day of the clock's month in UTC and of each of the 24 after it."""
    month = now.astimezone(UTC).date().replace(day=1)
    months = [month]
    for _ in range(MONTHS_AHEAD):
        months.append(_next_month(months[-1]))
    return tuple(months)


def _make_audit_months(connection: Connection, now: datetime) -> None:
    """Creates the audit log's missing monthly partitions, from the clock's month through 24 ahead."""
    for month in audit_months(now):
        connection.execute(
            sql.SQL("CREATE TABLE IF NOT EXISTS {} PARTITION OF fcon.audit FOR VALUES FROM ({}) TO ({})").format(
                sql.Identifier("fcon", f"audit_{month:%Y_%m}"),
                sql.Literal(f"{month.isoformat()} 00:00:00+00"),
                sql.Literal(f"{_next_month(month).isoformat()} 00:00:00+00"),
            )
        )


def record_days(now: datetime) -> tuple[date, ...]:
    """The clock's day in UTC and each of the 90 after it: the day partitions of each table split by day."""
    today = now.astimezone(UTC).date()
    return tuple(today + timedelta(days=ahead) for ahead in range(RECORD_DAYS_AHEAD + 1))


def _make_days(connection: Connection, now: datetime) -> None:
    """Creates the missing daily partitions of each table split by day, from the clock's day through 90 ahead."""
    for table in DAILY_TABLES:
        for day in record_days(now):
            connection.execute(
                sql.SQL("CREATE TABLE IF NOT EXISTS {} PARTITION OF {} FOR VALUES FROM ({}) TO ({})").format(
                    sql.Identifier("fcon", f"{table}_{day:%Y%m%d}"),
                    sql.Identifier("fcon", table),
                    sql.Literal(f"{day.isoformat()} 00:00:00+00"),
                    sql.Literal(f"{(day + timedelta(days=1)).isoformat()} 00:00:00+00"),
                )
            )


def day_of(table: str, partition: str) -> date:
    """The day the partition `partition` of the table `table` split by day holds, read from its name `<table>_YYYYMMDD`."""
    return datetime.strptime(partition.removeprefix(f"{table}_"), "%Y%m%d").replace(tzinfo=UTC).date()


def _drop_empty_past_days(connection: Connection, now: datetime) -> None:
    """Drops each day before the clock's (UTC) of each table split by day that holds no row: retention emptied it."""
    today = now.astimezone(UTC).date()
    for table in DAILY_TABLES:
        for (name,) in connection.execute(DAYS_OF, {"parent": f"fcon.{table}"}).fetchall():
            day = sql.Identifier("fcon", str(name))
            if day_of(table, str(name)) >= today:
                continue
            if connection.execute(sql.SQL("SELECT EXISTS (SELECT FROM {})").format(day)).fetchone() == (False,):
                connection.execute(sql.SQL("DROP TABLE {}").format(day))


def _grant(connection: Connection, app_user: str) -> None:
    """Gives `app_user` the app's rights, unless it is the owner this connection signs in as.

    It reads and writes every `fcon` table, only reads and adds to `fcon.audit` and its months, and
    may empty (`TRUNCATE`) each day of a table split by day, so retention empties a day at a time
    (ADR 0039).
    """
    owner = connection.execute("SELECT current_user").fetchone()
    if owner is not None and owner[0] == app_user:
        return
    user = sql.Identifier(app_user)
    connection.execute(sql.SQL("GRANT USAGE ON SCHEMA fcon TO {}").format(user))
    connection.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA fcon TO {}").format(user))
    months = connection.execute(
        "SELECT inhrelid::regclass::text FROM pg_inherits WHERE inhparent = 'fcon.audit'::regclass"
    ).fetchall()
    for (table,) in [("fcon.audit",), *months]:
        connection.execute(
            sql.SQL("REVOKE UPDATE, DELETE, TRUNCATE ON {} FROM {}").format(
                sql.Identifier(*str(table).split(".")), user
            )
        )
    for daily in DAILY_TABLES:
        days = connection.execute(
            "SELECT inhrelid::regclass::text FROM pg_inherits WHERE inhparent = %s::regclass", [f"fcon.{daily}"]
        ).fetchall()
        for (day,) in days:
            connection.execute(sql.SQL("GRANT TRUNCATE ON {} TO {}").format(sql.Identifier(*str(day).split(".")), user))


def upgrade(
    url: str,
    clock: Clock,
    *,
    directory: Path = MIGRATIONS,
    on_wait: Callable[[], None] = lambda: None,
    app_user: str | None = None,
) -> UpgradeResult:
    """Applies every waiting upgrade file, unless one that ran has changed.

    `on_wait` is called once when another upgrade holds the lock, before waiting for it.
    `app_user`, when it is not the owner `url` signs in as, is granted the app's rights. A file
    that fails raises the driver's error; the ones before it stay. A file outside a transaction
    holding more than one statement raises `ValueError` before anything is applied.
    """
    migrations = read_migrations(directory)
    for migration in migrations:
        if not migration.in_transaction and migration.statements > 1:
            raise ValueError(
                f"upgrade {migration.name} runs outside a transaction, so it must hold one statement,"
                f" not {migration.statements}"
            )
    with _connect(url) as lock, _connect(url) as connection:
        _lock(lock, on_wait)
        status = read_status(connection, migrations)
        if status.changed:
            return UpgradeResult(applied=(), changed=tuple(ran.name for ran in status.changed))
        waiting = [migration for migration in migrations if migration.name in status.waiting]
        for migration in waiting:
            _apply(connection, migration, clock.now())
        _make_audit_months(connection, clock.now())
        _make_days(connection, clock.now())
        _drop_empty_past_days(connection, clock.now())
        if app_user is not None:
            _grant(connection, app_user)
    return UpgradeResult(applied=tuple(migration.name for migration in waiting))
