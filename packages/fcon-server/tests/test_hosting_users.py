"""The pool of host users: finding them, making their folders, running a process as one, cleaning one (host-isolation, decisions 3 and 4).

Switching to another user needs root, so the user database, the folders' owner and the process
start are stand-ins here; the isolation tests do it for real, as root, with the pool's users.
"""

import os
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from fcon_server.hosting import users
from fcon_server.hosting.cleaning import FOLDER_MODE
from fcon_server.hosting.users import (
    HostUsers,
    NoFreeUserError,
    PoolError,
    PoolUser,
    Ran,
    clean,
    find_pool_users,
    make_folders,
    run_as,
)

BASE = Path("/var/lib/fcon/hosts")


def _entries(monkeypatch: pytest.MonkeyPatch, **ids: tuple[int, int]) -> None:
    """A user database holding the users named, each with its user and group ids."""

    def getpwnam(name: str) -> SimpleNamespace:
        if name not in ids:
            raise KeyError(name)
        uid, gid = ids[name]
        return SimpleNamespace(pw_name=name, pw_uid=uid, pw_gid=gid)

    monkeypatch.setattr("pwd.getpwnam", getpwnam)


def test_the_pools_users_are_found_by_name_each_with_its_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    _entries(monkeypatch, **{"fcon-host-1": (20001, 20001), "fcon-host-2": (20002, 20002)})

    found = find_pool_users(2, BASE)

    assert found == (
        PoolUser("fcon-host-1", 20001, 20001, BASE / "fcon-host-1"),
        PoolUser("fcon-host-2", 20002, 20002, BASE / "fcon-host-2"),
    )


@pytest.mark.parametrize(
    ("ids", "said"),
    [
        ({"fcon-host-1": (20001, 20001)}, "there is no user fcon-host-2"),
        ({"fcon-host-1": (0, 20001), "fcon-host-2": (20002, 20002)}, "fcon-host-1 is root"),
        ({"fcon-host-1": (20001, 0), "fcon-host-2": (20002, 20002)}, "fcon-host-1 is in root's group"),
        ({"fcon-host-1": (20001, 20001), "fcon-host-2": (20001, 20002)}, "fcon-host-2 shares a user or group id"),
        ({"fcon-host-1": (20001, 20001), "fcon-host-2": (20002, 20001)}, "fcon-host-2 shares a user or group id"),
    ],
)
def test_a_pool_user_missing_or_not_its_own_is_refused(
    monkeypatch: pytest.MonkeyPatch, ids: dict[str, tuple[int, int]], said: str
) -> None:
    _entries(monkeypatch, **ids)

    with pytest.raises(PoolError, match=said):
        find_pool_users(2, BASE)


@pytest.fixture
def chowned(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int, int]]:
    """Every folder handed over (its name, user and group), instead of handing it: only root may."""
    handed: list[tuple[str, int, int]] = []

    def chown(path: Path, uid: int, gid: int, *, follow_symlinks: bool = True) -> None:
        assert not follow_symlinks
        handed.append((Path(path).name, uid, gid))

    monkeypatch.setattr(os, "chown", chown, raising=False)  # none on Windows
    monkeypatch.setattr(users, "ROOT", os.getuid() if sys.platform != "win32" else 0)  # this test's user owns its base
    return handed


def _pool(base: Path) -> tuple[PoolUser, ...]:
    """Two pool users whose folders are in `base`."""
    return tuple(PoolUser(f"fcon-host-{k}", 20000 + k, 20000 + k, base / f"fcon-host-{k}") for k in (1, 2))


@pytest.mark.skipif(sys.platform == "win32", reason="folders' owners and modes are POSIX's")
def test_each_pool_user_gets_its_folder_set_to_its_mode_then_handed_over(
    tmp_path: Path, chowned: list[tuple[str, int, int]]
) -> None:
    tmp_path.chmod(0o755)
    (tmp_path / "fcon-host-2").mkdir(mode=0o777)  # left by an earlier worker, still this one's

    make_folders(_pool(tmp_path), tmp_path)

    assert chowned == [("fcon-host-1", 20001, 0), ("fcon-host-2", 20002, 0)]
    assert {stat.S_IMODE((tmp_path / name).stat().st_mode) for name in ("fcon-host-1", "fcon-host-2")} == {FOLDER_MODE}


@pytest.mark.skipif(sys.platform == "win32", reason="folders' owners and modes are POSIX's")
def test_a_folder_already_handed_over_is_handed_over_again_as_it_is(
    tmp_path: Path, chowned: list[tuple[str, int, int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    tmp_path.chmod(0o755)
    (tmp_path / "fcon-host-1").mkdir(mode=0o700)
    monkeypatch.setattr(os, "geteuid", lambda: 12345)  # its owner is now another user than the worker

    make_folders(_pool(tmp_path)[:1], tmp_path)

    assert chowned == [("fcon-host-1", 20001, 0)]
    assert stat.S_IMODE((tmp_path / "fcon-host-1").stat().st_mode) == 0o700  # its owner's cleaning sets it


def _nothing(_base: Path) -> None:
    """No base folder at all."""


def _a_file(base: Path) -> None:
    """A file where the base folder should be."""
    base.write_text("x")


def _open_to_all(base: Path) -> None:
    """A base folder anyone can write to."""
    base.mkdir()
    base.chmod(0o777)


def _a_link_for_a_users_folder(base: Path) -> None:
    """A base folder whose first user's folder is a link to another."""
    base.mkdir()
    base.chmod(0o755)
    (base / "fcon-host-1").symlink_to("/etc")


@pytest.mark.skipif(sys.platform == "win32", reason="folders' owners and modes are POSIX's")
@pytest.mark.parametrize(
    ("make", "said"),
    [
        (_nothing, "does not exist"),
        (_a_file, "is not a folder"),
        (_open_to_all, "others can write to it"),
        (_a_link_for_a_users_folder, "fcon-host-1 is not"),
    ],
)
def test_a_base_folder_others_could_change_is_refused(
    tmp_path: Path, chowned: list[tuple[str, int, int]], make: Callable[[Path], None], said: str
) -> None:
    base = tmp_path / "hosts"
    make(base)

    with pytest.raises(PoolError, match=said):
        make_folders(_pool(base)[:1], base)
    assert chowned == []


@pytest.mark.skipif(sys.platform == "win32", reason="folders' owners and modes are POSIX's")
def test_a_base_folder_not_roots_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tmp_path.chmod(0o755)
    monkeypatch.setattr(users, "ROOT", 12345)

    with pytest.raises(PoolError, match="is not root's"):
        make_folders(_pool(tmp_path), tmp_path)


class _Started:
    """A stand-in for a started process: what it was started with, and how it ends."""

    def __init__(self, arguments: list[str], **options: Any) -> None:
        self.arguments = arguments
        self.options = options
        self.returncode = 0
        _Started.last = self

    last: _Started

    def communicate(self, timeout: float) -> tuple[bytes, bytes]:
        if timeout < 0:
            raise subprocess.TimeoutExpired(self.arguments, timeout)
        return b"out", b"err"

    def wait(self) -> int:
        self.waited = True
        return 0

    waited = False


def test_a_process_runs_as_the_pool_user_with_no_other_group_private_files_and_no_server_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(subprocess, "Popen", _Started)
    monkeypatch.setenv("FCON_DATABASE_URL", "postgresql://worker:secret@db/fcon")
    user = _pool(BASE)[0]

    ran = run_as(user, ["-m", "fcon_sdk.boundary.lockdown"])

    started = _Started.last
    assert ran == Ran(0, b"out", b"err")
    assert started.arguments == [sys.executable, "-I", "-m", "fcon_sdk.boundary.lockdown"]
    assert {name: started.options[name] for name in ("user", "group", "extra_groups", "umask", "cwd")} == {
        "user": 20001,
        "group": 20001,
        "extra_groups": [],
        "umask": 0o077,
        "cwd": user.folder,
    }
    environment = started.options["env"]
    assert (environment["HOME"], environment["TMPDIR"]) == (str(user.folder), str(user.folder / "tmp"))
    assert not any(name.startswith("FCON_") for name in environment)


def test_a_process_that_does_not_end_in_time_is_said_to_have_no_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "Popen", _Started)

    assert run_as(_pool(BASE)[0], ["-c", "pass"], cwd=Path("/"), time_limit_s=-1) == Ran(None, b"", b"")
    assert _Started.last.options["cwd"] == Path("/")
    deadline = time.monotonic() + 10
    while not _Started.last.waited and time.monotonic() < deadline:  # waited for on a thread of its own
        time.sleep(0.01)
    assert _Started.last.waited


@pytest.mark.parametrize(
    ("ran", "said"),
    [
        (Ran(0, b"", b""), None),
        (
            Ran(1, b"", b"cleaning: could not clean uid 20001: 1 process still runs\n"),
            "could not clean uid 20001: 1 process still runs",
        ),
        (Ran(1, b"", b""), "it ended with 1"),
        (Ran(None, b"", b""), "it did not end within 60 s"),
    ],
)
def test_cleaning_a_pool_user_runs_as_that_user_and_says_why_it_failed(
    monkeypatch: pytest.MonkeyPatch, ran: Ran, said: str | None
) -> None:
    asked: list[tuple[PoolUser, list[str], dict[str, object]]] = []

    def run(user: PoolUser, arguments: list[str], **options: object) -> Ran:
        asked.append((user, arguments, options))
        return ran

    monkeypatch.setattr(users, "run_as", run)
    user = _pool(BASE)[0]

    assert clean(user) == said
    assert asked == [
        (user, ["-m", "fcon_server.hosting.cleaning", str(user.folder)], {"cwd": Path("/"), "time_limit_s": 60.0})
    ]


def _host_users(*failing: str) -> tuple[HostUsers, list[str]]:
    """The pool's two users, and the names of those cleaned, in order; those `failing` can't be cleaned."""
    cleaned: list[str] = []

    def cleaning(user: PoolUser) -> str | None:
        cleaned.append(user.name)
        return "1 process still runs" if user.name in failing else None

    return HostUsers(_pool(BASE), clean=cleaning), cleaned


def test_a_host_takes_a_free_pool_user_once_it_is_cleaned() -> None:
    pool, cleaned = _host_users()

    first, second = pool.take(), pool.take()

    assert (first.name, second.name) == ("fcon-host-1", "fcon-host-2")
    assert cleaned == ["fcon-host-1", "fcon-host-2"]


def test_no_two_hosts_share_a_pool_user_and_one_given_back_is_cleaned_and_free_again() -> None:
    pool, cleaned = _host_users()
    first, _second = pool.take(), pool.take()
    with pytest.raises(NoFreeUserError):
        pool.take()

    pool.give_back(first)

    assert pool.take() == first
    assert cleaned == ["fcon-host-1", "fcon-host-2", "fcon-host-1", "fcon-host-1"]


def test_a_pool_user_that_cannot_be_cleaned_is_never_given_out(caplog: pytest.LogCaptureFixture) -> None:
    pool, _cleaned = _host_users("fcon-host-1")

    taken = pool.take()
    pool.give_back(taken)

    assert taken.name == "fcon-host-2"
    assert pool.take() == taken
    with pytest.raises(NoFreeUserError):
        pool.take()
    assert "pool user fcon-host-1 is not given to another host: it could not be cleaned: 1 process still runs" in (
        caplog.text
    )


def test_a_pool_user_given_back_that_cannot_be_cleaned_is_not_free_again() -> None:
    cleanings = iter([None, "1 process still runs"])
    pool = HostUsers(_pool(BASE)[:1], clean=lambda _user: next(cleanings))

    pool.give_back(pool.take())

    with pytest.raises(NoFreeUserError):
        pool.take()


def test_with_every_pool_user_taken_an_idle_host_is_stopped_to_free_one() -> None:
    pool, _cleaned = _host_users()
    first, _second = pool.take(), pool.take()

    def stop_an_idle_host() -> bool:
        pool.give_back(first)  # as an idle host's end does
        return True

    pool.make_room = stop_an_idle_host

    assert pool.take() == first


def test_with_no_idle_host_to_stop_there_is_no_free_pool_user() -> None:
    pool, _cleaned = _host_users()
    _taken = (pool.take(), pool.take())
    asked: list[bool] = []

    def no_idle_host() -> bool:
        asked.append(True)
        return False

    pool.make_room = no_idle_host

    with pytest.raises(NoFreeUserError, match="every host user is taken"):
        pool.take()
    assert asked == [True]


def test_stopping_a_pool_users_processes_runs_its_cleaning_and_logs_a_failure(caplog: pytest.LogCaptureFixture) -> None:
    pool, cleaned = _host_users("fcon-host-1")

    pool.stop(_pool(BASE)[0])

    assert cleaned == ["fcon-host-1"]
    assert "the processes of pool user fcon-host-1 were not all stopped: 1 process still runs" in caplog.text


def test_stopping_a_pool_users_processes_that_all_stop_logs_nothing(caplog: pytest.LogCaptureFixture) -> None:
    pool, cleaned = _host_users()

    pool.stop(_pool(BASE)[1])

    assert cleaned == ["fcon-host-2"]
    assert caplog.text == ""
