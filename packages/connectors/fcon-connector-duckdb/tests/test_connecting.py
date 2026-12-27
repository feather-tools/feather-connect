"""Opening a DuckDB file for one call, waiting for a busy one, and signing in to MotherDuck (connector-duckdb, design 3, 4, 8; ADR 0058).

Spec: duckdb-connector, "A busy file is waited for, and named", "A missing file is never made", "The
connection's settings choose a file or MotherDuck". A program of its own holds the file, as another
worker's host or a report would. MotherDuck itself is out of reach of a test: what is checked is what
DuckDB is asked to open.
"""

import os
import platform
import re
import stat
import subprocess
import sys
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import duckdb
import pytest

from fcon_connector_duckdb import connecting
from fcon_connector_duckdb.connecting import connected, rows_of
from fcon_connector_duckdb.errors import Where
from fcon_connector_duckdb.settings import DuckDBSettings
from fcon_connector_duckdb.statements import trusted
from fcon_connector_duckdb.writing import TableWriter
from fcon_sdk.changes import Fail, Outcome, Outcomes, Retry
from fcon_sdk.engine.context import RunContext

from .conftest import MakeContext, Shop, block, upsert

# Opens the file named first, for writing unless told "read", says so, and holds it until its input closes.
HOLDER = (
    "import duckdb, sys; held = duckdb.connect(sys.argv[1], read_only=sys.argv[2] == 'read');"
    " print('open', flush=True); sys.stdin.read()"
)
TOKEN = "a-made-up-token"
# Who holds a file (DuckDB for Windows names nobody), file modes and the umask are POSIX's: the worker runs on Linux.
POSIX_ONLY = pytest.mark.skipif(
    sys.platform == "win32", reason="who holds a file, file modes and the umask are POSIX's"
)


@contextmanager
def held(shop: Shop, how: str = "write") -> Generator[subprocess.Popen[str]]:
    """The shop's file, open in another program for the block."""
    with subprocess.Popen(
        [sys.executable, "-c", HOLDER, str(shop.path), how], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as program:
        assert program.stdout is not None and program.stdout.readline() == "open\n"
        yield program
        program.communicate("")


def _opens(ctx: RunContext, settings: DuckDBSettings, *, read_only: bool = False) -> object:
    """What a call through `connected` reads from the database."""
    with connected(ctx, settings, Where(settings, "the database"), read_only=read_only) as connection:
        return connection.execute("SELECT current_setting('TimeZone')").fetchone()


@pytest.fixture
def briefly(monkeypatch: pytest.MonkeyPatch) -> None:
    """A busy file waited for a moment only."""
    monkeypatch.setattr(connecting, "BUSY_WAIT_S", 0.3)


@POSIX_ONLY
@pytest.mark.usefixtures("briefly")
@pytest.mark.parametrize(("how", "read_only"), [("write", True), ("write", False), ("read", False)])
def test_a_busy_file_is_tried_again_naming_the_program_that_holds_it(
    shop: Shop, context: MakeContext, how: str, read_only: bool
):
    with held(shop, how) as program, pytest.raises(Retry) as busy:
        _opens(context(shop.settings()), shop.settings(), read_only=read_only)

    name = Path(sys.executable).resolve().name
    assert busy.value.reason == f"the file {shop.path} is busy: {name} (process {program.pid}) has it open"


def test_two_readers_share_the_file(shop: Shop, context: MakeContext):
    with held(shop, "read"):
        assert _opens(context(shop.settings()), shop.settings(), read_only=True) == ("UTC",)


def test_a_block_is_written_once_the_file_is_free(shop: Shop, context: MakeContext):
    shop.create_change_table()
    shop.execute("CREATE TABLE order_copy (order_id INTEGER)")
    sent = block(upsert({"order_id": 1001}))
    code = "import duckdb, sys, time; held = duckdb.connect(sys.argv[1]); print('open', flush=True); time.sleep(0.5)"

    with subprocess.Popen([sys.executable, "-c", code, str(shop.path)], stdout=subprocess.PIPE, text=True) as program:
        assert program.stdout is not None and program.stdout.readline() == "open\n"
        written = TableWriter("upsert", table="order_copy", key="order_id").write(context(shop.settings()), sent)

    assert written == Outcomes({"1001#0": Outcome("applied")})
    assert shop.rows("FROM order_copy") == [{"order_id": 1001}]


def test_a_call_told_to_stop_does_not_wait_for_a_busy_file(shop: Shop, context: MakeContext):
    ctx = context(shop.settings())
    ctx.cancelled = True
    started = time.monotonic()

    with held(shop), pytest.raises(Retry):
        _opens(ctx, shop.settings())

    assert time.monotonic() - started < connecting.BUSY_WAIT_S


@pytest.mark.usefixtures("briefly")
@pytest.mark.parametrize(
    ("said", "named"),
    [
        ('Could not set lock on file "f": Conflicting lock is held in PID 4711. See also https://duckdb.org', "process 4711"),
        ('Could not set lock on file "f": Conflicting lock is held in /usr/bin/duckdb (PID 0)', "another program"),
        ('Cannot open file "f": The process cannot access the file because it is being used by another process.',
         "another program"),
    ],
    ids=["a-program-without-a-name", "outside-the-container", "windows"],
)  # fmt: skip
def test_as_much_of_who_holds_a_busy_file_is_named_as_duckdb_tells(
    shop: Shop, context: MakeContext, monkeypatch: pytest.MonkeyPatch, said: str, named: str
):
    def in_use(*_: object, **__: object) -> None:
        raise duckdb.IOException(f"IO Error: {said}")

    monkeypatch.setattr(duckdb, "connect", in_use)

    with pytest.raises(Retry, match=f"is busy: {named} has it open$"):
        _opens(context(shop.settings()), shop.settings())


@pytest.mark.parametrize("read_only", [True, False])
def test_a_missing_file_is_named_with_the_machine_and_never_made(tmp_path: Path, context: MakeContext, read_only: bool):
    path = tmp_path / "gone" / "shop.duckdb"
    settings = DuckDBSettings.resolve(environment={"database": str(path)}).values

    with pytest.raises(Fail) as failed:
        _opens(context(settings), settings, read_only=read_only)

    assert failed.value.reason.startswith(f"there is no file {path} on the machine {platform.node()}: ")
    assert list(tmp_path.iterdir()) == []


def test_a_folder_is_no_file(tmp_path: Path, context: MakeContext):
    settings = DuckDBSettings.resolve(environment={"database": str(tmp_path)}).values

    with pytest.raises(Fail, match="^there is no file "):
        _opens(context(settings), settings)


@pytest.mark.parametrize(
    "database", ["shop.duckdb", ":memory:", "", "sqlite:/data/shop.db", "md:", "md:a?b=c", "md:a/b"]
)
def test_a_database_that_is_neither_a_full_path_nor_motherducks_is_refused(context: MakeContext, database: str):
    settings = DuckDBSettings.resolve(environment={"database": database}, secrets={"motherduck-token": TOKEN}).values

    with pytest.raises(Fail, match=r"is neither a file's full path, such as /data/analytics/shop\.duckdb, nor a "):
        _opens(context(settings), settings)


def test_a_file_that_is_no_duckdb_database_fails(tmp_path: Path, context: MakeContext):
    path = tmp_path / "notes.txt"
    path.write_text("not a database" * 1000, encoding="utf-8")
    settings = DuckDBSettings.resolve(environment={"database": str(path)}).values

    with pytest.raises(
        Fail,
        match=f"^the file {re.escape(str(path))} can't be opened: The file .* is not a valid DuckDB database file!$",
    ):
        _opens(context(settings), settings)


@POSIX_ONLY
def test_a_file_the_workers_user_may_not_open_says_what_to_do(
    shop: Shop, context: MakeContext, monkeypatch: pytest.MonkeyPatch
):
    def refused(*_: object, **__: object) -> None:
        raise duckdb.IOException(f'IO Error: Cannot open file "{shop.path}": Permission denied')

    monkeypatch.setattr(duckdb, "connect", refused)

    with pytest.raises(Fail, match=f"^the worker's user may not open {shop.path}: let every user that runs packages"):
        _opens(context(shop.settings()), shop.settings())


@POSIX_ONLY
def test_a_folder_the_workers_user_may_not_enter_says_what_to_do(
    shop: Shop, context: MakeContext, monkeypatch: pytest.MonkeyPatch
):
    def refused(*_: object, **__: object) -> os.stat_result:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "stat", refused)

    with pytest.raises(Fail, match=f"^the worker's user may not open {shop.path}: "):
        _opens(context(shop.settings()), shop.settings())


@POSIX_ONLY
def test_what_duckdb_makes_beside_the_file_is_as_open_as_the_file(shop: Shop, context: MakeContext):
    shop.path.chmod(0o666)
    habit = os.umask(0o077)  # a package host's: its files are its own (ADR 0046)
    try:
        with connected(context(shop.settings()), shop.settings(), Where(shop.settings(), "the database")) as connection:
            connection.execute("CREATE TABLE orders (order_id INTEGER)")
            [log] = [each for each in shop.path.parent.iterdir() if each != shop.path]
            assert (log.name, stat.S_IMODE(log.stat().st_mode)) == ("shop.duckdb.wal", 0o666)
        assert os.umask(0o077) == 0o077
    finally:
        os.umask(habit)


@POSIX_ONLY
def test_what_does_not_fit_in_memory_goes_to_a_folder_only_this_process_enters(
    shop: Shop, context: MakeContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "own"))
    (tmp_path / "own").mkdir()
    shop.path.chmod(0o666)

    with connected(context(shop.settings()), shop.settings(), Where(shop.settings(), "the database")) as connection:
        [folder] = connection.execute("SELECT current_setting('temp_directory')").fetchone() or [""]

    assert (Path(folder).parent, stat.S_IMODE(Path(folder).stat().st_mode)) == (tmp_path / "own", 0o700)


def test_a_long_statement_shows_no_progress_bar_in_the_packages_output(shop: Shop, context: MakeContext):
    settings = shop.settings()

    with connected(context(settings), settings, Where(settings, "the database")) as connection:
        assert connection.execute("SELECT current_setting('enable_progress_bar')").fetchone() == (False,)


def test_sql_on_a_file_reaches_no_other_file_loads_no_extension_and_cannot_undo_it(shop: Shop, context: MakeContext):
    settings = shop.settings()

    for statement in ("ATTACH '/tmp/other.duckdb'", "INSTALL httpfs", "SET enable_external_access = true"):
        with pytest.raises(Fail), connected(context(settings), settings, Where(settings, "the database")) as connection:
            connection.execute(statement)


def test_duckdb_keeps_inside_an_eighth_of_the_hosts_address_space(
    shop: Shop, context: MakeContext, monkeypatch: pytest.MonkeyPatch
):
    if sys.platform == "win32":
        pytest.skip("a process's address space is limited through POSIX's resource")
    import resource  # POSIX only, so imported where Windows never reaches

    def limited(_: int) -> tuple[int, int]:
        return 4096 * 1024 * 1024, -1  # the soft limit, which the connector reads; the hard one is unlimited

    monkeypatch.setattr(resource, "getrlimit", limited)
    settings = shop.settings()

    with connected(context(settings), settings, Where(settings, "the database")) as connection:
        found = connection.execute("SELECT current_setting('memory_limit'), current_setting('threads')").fetchone()

    assert found is not None and (found[0], found[1] <= connecting.MOST_THREADS) == ("488.2 MiB", True)


class _MotherDuck:
    """Stands in for `duckdb.connect`: keeps what it was asked to open, and opens the shop's file instead."""

    def __init__(self, shop: Shop) -> None:
        self.asked: list[tuple[str, dict[str, Any]]] = []
        self._shop = shop
        self._connect = duckdb.connect

    def __call__(self, database: str, config: dict[str, Any]) -> duckdb.DuckDBPyConnection:
        """The shop's file, in place of the MotherDuck database asked for."""
        self.asked.append((database, config))
        return self._connect(str(self._shop.path))


@pytest.fixture
def motherduck(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> _MotherDuck:
    """MotherDuck stood in for by the shop's file."""
    stand_in = _MotherDuck(shop)
    monkeypatch.setattr(duckdb, "connect", stand_in)
    return stand_in


def _of_motherduck() -> DuckDBSettings:
    """A side's settings for the MotherDuck database "shop", with its token."""
    return DuckDBSettings.resolve(environment={"database": "md:shop"}, secrets={"motherduck-token": TOKEN}).values


def test_motherduck_is_opened_for_its_one_database_the_token_apart_from_the_address(
    motherduck: _MotherDuck, context: MakeContext
):
    settings = _of_motherduck()

    assert _opens(context(settings), settings) == ("UTC",)
    [(address, config)] = motherduck.asked
    assert (address, config["motherduck_token"]) == ("md:shop?attach_mode=single&dbinstance_inactivity_ttl=0s", TOKEN)


def test_rows_of_motherduck_come_straight_from_it(shop: Shop, motherduck: _MotherDuck, context: MakeContext):
    settings = _of_motherduck()

    with rows_of(
        context(settings), settings, Where(settings, "the query"), lambda _: (trusted("SELECT ? AS n"), [7])
    ) as rows:
        assert rows.fetchall() == [(7,)]

    assert len(motherduck.asked) == 1


def test_a_token_motherduck_refuses_fails_the_call_in_its_words_without_the_token(
    context: MakeContext, monkeypatch: pytest.MonkeyPatch
):
    def refused(*_: object, **__: object) -> None:
        raise duckdb.InvalidInputException(f"Invalid Input Error: your token {TOKEN} is not valid\nsee the docs")

    monkeypatch.setattr(duckdb, "connect", refused)

    with pytest.raises(Fail, match="^MotherDuck could not be opened: your token … is not valid$"):
        _opens(context(_of_motherduck()), _of_motherduck())


def test_motherduck_without_its_token_is_refused_before_anything_is_opened(
    motherduck: _MotherDuck, context: MakeContext
):
    settings = DuckDBSettings.resolve(environment={"database": "md:shop"}).values

    with pytest.raises(Fail, match="^MotherDuck needs an access token: set the side's secret motherduck-token$"):
        _opens(context(settings), settings)

    assert motherduck.asked == []
