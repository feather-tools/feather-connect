"""Opening a side's database for one call, and closing it after: a file or MotherDuck (design 3, 4 and 8; ADR 0058).

DuckDB lets one process write a file, or several read it, never both at once. So a file is opened
only for a block (`connected`), or for as long as a read takes its rows out (`rows_of`), and a file
another program holds is tried for `BUSY_WAIT_S`, then raises `Retry` naming that program. A file
that is not there is refused, never made. What DuckDB makes beside the file, its write-ahead log,
gets the file's own permissions, so the next host, another user of the machine (ADR 0046), can
open one that a crash left. For a file, SQL reaches nothing else: no other file, no address, no
extension. MotherDuck is opened for its one database, with the side's token, which is revealed
only here. Every session is in UTC, with memory and threads that fit a package host's limits.
"""

import os
import platform
import re
import stat
import sys
import tempfile
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path

import duckdb

from fcon_connector_duckdb.errors import CLOSED_OFF, Where, not_opened, not_signed_in, reported
from fcon_connector_duckdb.settings import MOTHERDUCK, DuckDBSettings
from fcon_connector_duckdb.statements import Sql, filled
from fcon_sdk.changes import Fail, Retry
from fcon_sdk.connectors import Context

type Connection = duckdb.DuckDBPyConnection
type Config = dict[str, str | bool | int | float | list[str]]  # as `duckdb.connect` takes it

BUSY_WAIT_S = 10.0  # how long a busy file is tried: inside the 15 s a self-check's line has
BUSY_POLL_S = 0.1
# DuckDB's share of a host's limited address space. It takes much more than its memory limit says, and more
# with each thread: sorting 6 million rows took 2.9 of 4 GB with a quarter and 4 threads, 2.0 GB with these, as fast.
MOST_THREADS = 2
MEMORY_SHARE = 8
_MB = 1024 * 1024
_LOCKED = re.compile(r"Could not set lock on file|being used by another process")  # POSIX's words, then Windows's
_HOLDER = re.compile(r"held in (?:(?P<program>\S.*?) )?\(?PID (?P<pid>[1-9]\d*)")  # 0: one this process can't see
_MOTHERDUCK_NAME = re.compile(re.escape(MOTHERDUCK) + r"[\w -]+")
NOT_A_PATH = (
    "the database {database} is neither a file's full path, such as /data/analytics/shop.duckdb, nor a "
    "MotherDuck database, such as md:shop"
)
NO_TOKEN = "MotherDuck needs an access token: set the side's secret motherduck-token"  # noqa: S105  # says one is missing
MISSING = (
    "there is no file {path} on the machine {machine}: create it with its tables, where every worker that runs "
    "this flow finds it, or use a MotherDuck database"
)


@contextmanager
def connected(
    ctx: Context, settings: DuckDBSettings, where: Where, *, read_only: bool = False
) -> Generator[Connection]:
    """The side's database, open for the block and closed after it; a file `read_only` lets other readers in.

    Raises `Retry` for a busy file or a passing problem, `Fail` for a lasting one, after logging it.
    """
    with reported(ctx, where), _opened(ctx, settings, read_only=read_only) as connection:
        _held_back(connection, settings)
        yield connection


@contextmanager
def rows_of(
    ctx: Context, settings: DuckDBSettings, where: Where, statement: Callable[[Connection], tuple[Sql, list[object]]]
) -> Generator[Connection]:
    """The rows `statement` asks for, ready to fetch from the connection given; a file is closed again before the block starts.

    `statement` gives the statement and its parameters, and may ask the open database for its columns. A file's rows are copied into a temporary DuckDB file in the host's own folder, in their order:
    all of one moment, however long the hub takes to store them. MotherDuck's come straight from it.
    """
    if settings.is_motherduck:
        with connected(ctx, settings, where) as connection:
            yield connection.execute(*statement(connection))
        return
    with reported(ctx, where), tempfile.TemporaryDirectory(prefix="fcon-duckdb-") as folder:
        copy = Path(folder) / "rows.duckdb"
        with _opened(ctx, settings, read_only=True) as connection:
            connection.execute(filled("ATTACH {copy} AS fcon_rows (READ_WRITE)", copy=_text(copy)))
            _held_back(connection, settings)
            taken, params = statement(connection)
            connection.execute(filled("CREATE TABLE fcon_rows.main.taken AS {rows}", rows=taken), params)
        with duckdb.connect(str(copy), config=_limits()) as rows:
            _set_apart(rows)
            yield rows.execute("SELECT * FROM taken")


def _text(path: Path) -> Sql:
    """A path as an SQL text: `ATTACH` takes no parameter. The folder is one Python made, never a setting."""
    return Sql("'" + str(path).replace("'", "''") + "'")


def _set_apart(connection: Connection) -> None:
    """Sets the session to UTC, wherever the worker is, and keeps DuckDB's progress bar out of the package's output.

    A slice's time range, and a time written without its zone, then mean UTC.
    """
    connection.execute("SET TimeZone = 'UTC'")
    connection.execute("SET enable_progress_bar = false")


def _held_back(connection: Connection, settings: DuckDBSettings) -> None:
    """Sets the session up and, for a file, lets its SQL reach nothing but the database; then nothing can be set again."""
    _set_apart(connection)
    if not settings.is_motherduck:
        connection.execute("SET enable_external_access = false")
    connection.execute("SET lock_configuration = true")


@contextmanager
def _opened(ctx: Context, settings: DuckDBSettings, *, read_only: bool) -> Generator[Connection]:
    """The side's database opened as its settings say, closed after the block; raises `Fail` for settings that name none."""
    if settings.is_motherduck:
        with _motherduck(settings) as connection:
            yield connection
        return
    path = Path(settings.database)
    if not path.is_absolute():
        raise Fail(NOT_A_PATH.format(database=settings.database))
    config: Config = {**_limits(), "autoinstall_known_extensions": False, "autoload_known_extensions": False}
    with _made_as_open_as(path), _file(ctx, path, config, read_only=read_only) as connection:
        yield connection


def _motherduck(settings: DuckDBSettings) -> Connection:
    """MotherDuck's database, opened with the side's token, for that database only (`attach_mode=single`)."""
    if not _MOTHERDUCK_NAME.fullmatch(settings.database):
        raise Fail(NOT_A_PATH.format(database=settings.database))
    if settings.motherduck_token is None:
        raise Fail(NO_TOKEN)
    config: Config = {**_limits(), "motherduck_token": settings.motherduck_token.reveal()}
    # Without the last part DuckDB keeps the database's instance 15 minutes, in a host that lives longer
    # than a call, and refuses the same address with the other side's token, or a new one, meanwhile.
    address = f"{settings.database}?attach_mode=single&dbinstance_inactivity_ttl=0s"
    try:
        return duckdb.connect(address, config=config)
    except duckdb.InvalidInputException as err:
        raise not_signed_in(err, settings.motherduck_token.reveal()) from None


def _limits() -> Config:
    """DuckDB's memory, threads and folder for what doesn't fit in memory, inside this process's own limits.

    Makes the folder first, for this user only, in the temporary folder, which is the host's own in the image
    (ADR 0046): DuckDB would make it with the file's permissions, and nobody could enter it.
    """
    folder = Path(tempfile.gettempdir()) / "fcon-duckdb-memory"
    folder.mkdir(mode=0o700, exist_ok=True)
    limits: Config = {
        "threads": min(MOST_THREADS, os.cpu_count() or 1),
        "temp_directory": str(folder),
    }
    space = _address_space()
    return limits if space is None else limits | {"memory_limit": f"{space // MEMORY_SHARE // _MB}MB"}


def _address_space() -> int | None:
    """The address space this process may use, in bytes, as the worker limits a package host; None when it has no limit."""
    if sys.platform == "win32":  # pragma: no cover  # no `resource` module there
        return None
    import resource  # POSIX only, so imported where Windows never reaches

    soft, _ = resource.getrlimit(resource.RLIMIT_AS)
    return None if soft == resource.RLIM_INFINITY else soft


def _file(ctx: Context, path: Path, config: Config, *, read_only: bool) -> Connection:
    """The file opened, once no other program holds it.

    Raises `Retry` naming the program that still does after `BUSY_WAIT_S`, or `Fail` when DuckDB
    can't open the file.
    """
    give_up_at = time.monotonic() + BUSY_WAIT_S
    while True:
        try:
            return duckdb.connect(str(path), read_only=read_only, config=config)
        except duckdb.IOException as err:
            said = str(err)
            if not _LOCKED.search(said):
                raise not_opened(err, path) from None
            if ctx.cancelled or time.monotonic() >= give_up_at:
                raise Retry(reason=f"the file {path} is busy: {_holder(said)} has it open") from None
        time.sleep(BUSY_POLL_S)


def _holder(said: str) -> str:
    """The program that holds the file, as DuckDB's message names it: "python3.14 (process 4711)", or as much as it tells."""
    found = _HOLDER.search(said)
    if found is None:  # one outside this container, or DuckDB for Windows, which names none
        return "another program"
    process = f"process {found['pid']}"
    return f"{Path(found['program']).name} ({process})" if found["program"] else process


@contextmanager
def _made_as_open_as(path: Path) -> Generator[None]:
    """Gives every file made in the block the permissions of the file at `path`, whatever the process's own habit.

    Raises `Fail` when there is no such file, or the worker's user may not reach it.
    """
    try:
        mode = path.stat().st_mode
    except PermissionError:
        raise Fail(CLOSED_OFF.format(path=path)) from None
    except OSError:
        mode = 0
    if not stat.S_ISREG(mode):
        raise Fail(MISSING.format(path=path, machine=platform.node()))
    before = os.umask(~mode & 0o777)
    try:
        yield
    finally:
        os.umask(before)
