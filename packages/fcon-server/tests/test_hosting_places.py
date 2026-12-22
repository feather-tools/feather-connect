"""Where a process of package code runs, and how it starts: as the worker or as a pool user, with its limits (host-isolation, decisions 3 and 6).

A host, a load check and a connection's test start the same way: on a developer's machine in a
temporary folder of their own, as the worker's user; on a production worker in a pool user's
folder, as that user, with no other group and private files, its user's processes stopped by a
process run as that user. Each locks itself down first, with the limits it is given, before any
package code. Switching users needs root: here a stand-in starts the process; the isolation tests
do it for real.
"""

import io
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from fcon_sdk.boundary.lockdown import HostLimits
from fcon_server.hosting.process import KILL_WAIT_S, HostSetup, Place, start_host
from fcon_server.hosting.users import HostUsers, PoolUser
from fcon_server.worker.load_check import load_check

LINUX_ONLY = pytest.mark.skipif(sys.platform != "linux", reason="limits and no new privileges as /proc shows them")
LIMITS = HostLimits(memory_mb=4096, processes=256, open_files=1024)
USER = PoolUser("fcon-host-1", 20001, 20001, Path("/var/lib/fcon/hosts/fcon-host-1"))


def _pool(cleaned: list[str], stopped: list[str] | None = None) -> HostUsers:
    """A pool of one user whose cleanings, and the worker's kills of its processes, are recorded, and always succeed."""

    def clean(user: PoolUser) -> None:
        cleaned.append(user.name)

    def stop(user: PoolUser) -> None:
        (cleaned if stopped is None else stopped).append(f"{user.name} stopped")

    return HostUsers([USER], clean=clean, stop=stop)


def test_a_host_of_a_pool_has_its_process_limit_and_one_without_has_none() -> None:
    assert HostSetup(users=_pool([]), limits=LIMITS).host_limits() == LIMITS
    assert HostSetup(limits=LIMITS).host_limits() == HostLimits(memory_mb=4096, processes=None, open_files=1024)


def test_without_a_pool_a_process_runs_as_the_worker_in_a_temporary_folder_of_its_own() -> None:
    place = Place(HostSetup())
    folder = place.folder

    assert folder.is_dir()
    assert (place.uid, place.gid, place.extra_groups, place.umask) == (None, None, None, -1)
    assert place.environment({"PATH": "/bin"}) == {"PATH": "/bin"}
    place.free()
    place.free()  # freed once, however often asked
    assert not folder.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="sessions are POSIX's")
def test_without_a_pool_a_kill_stops_the_process_and_every_process_it_started() -> None:
    place = Place(HostSetup())
    started = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); time.sleep(60)",
        ],
        start_new_session=True,
    )

    place.kill(started)
    place.free()

    assert started.returncode is not None


def test_with_a_pool_a_process_runs_as_a_free_pool_user_in_its_folder_given_back_once() -> None:
    cleaned: list[str] = []
    pool = _pool(cleaned)

    place = Place(HostSetup(users=pool))

    assert place.folder == USER.folder
    assert (place.uid, place.gid, place.extra_groups, place.umask) == (20001, 20001, [], 0o077)
    assert place.environment({"PATH": "/bin", "HOME": "/root"}) == {
        "PATH": "/bin",
        "HOME": str(USER.folder),
        "TMPDIR": str(USER.folder / "tmp"),
    }
    place.free()
    place.free()
    assert cleaned == ["fcon-host-1", "fcon-host-1"]  # before its process, and once it is given back
    assert pool.take() == USER


class _Waited:
    """A stand-in for a started process: it records each wait's time limit, and ends at once or never."""

    def __init__(self, *, ends: bool = True) -> None:
        self.ends = ends
        self.pid = 4242
        self.waits: list[float | None] = []

    def wait(self, timeout: float | None = None) -> int:
        self.waits.append(timeout)
        if not self.ends and timeout is not None:
            raise subprocess.TimeoutExpired("host", timeout)
        return -9


def test_with_a_pool_a_kill_is_the_workers_own_kill_of_the_users_processes_then_a_wait_with_a_time_limit() -> None:
    cleaned: list[str] = []
    stopped: list[str] = []
    place = Place(HostSetup(users=_pool(cleaned, stopped)))
    started = _Waited()

    ended = place.kill(started)  # pyright: ignore[reportArgumentType]  # a stand-in

    assert ended == -9
    assert (cleaned, stopped) == (["fcon-host-1"], ["fcon-host-1 stopped"])  # given out cleaned, then killed
    assert started.waits == [KILL_WAIT_S]


def test_a_killed_process_that_does_not_end_in_time_is_waited_for_on_a_thread_of_its_own(
    caplog: pytest.LogCaptureFixture,
) -> None:
    place = Place(HostSetup(users=_pool([], [])))
    stuck = _Waited(ends=False)

    ended = place.kill(stuck)  # pyright: ignore[reportArgumentType]  # a stand-in

    assert ended is None
    deadline = time.monotonic() + 10
    while None not in stuck.waits and time.monotonic() < deadline:
        time.sleep(0.01)
    assert stuck.waits == [KILL_WAIT_S, None]
    assert f"did not end within {KILL_WAIT_S:g} s of its kill" in caplog.text


class _Started:
    """A stand-in for a started host: what it was started with, its streams, and an end at once."""

    last: _Started

    def __init__(self, arguments: list[str], **options: Any) -> None:
        self.arguments = arguments
        self.options = options
        self.stdin, self.stdout, self.stderr = io.BytesIO(), io.BytesIO(), io.BytesIO()
        self.pid = 4242
        self.returncode = 0
        _Started.last = self

    def poll(self) -> int:
        return 0

    def wait(self, timeout: float | None = None) -> int:
        return 0

    def kill(self) -> None:
        pass


def test_a_host_of_a_pool_starts_as_its_user_with_its_limits_isolated_from_its_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(subprocess, "Popen", _Started)
    cleaned: list[str] = []

    host = start_host(["/srv/package"], {"PATH": "/bin"}, HostSetup(users=_pool(cleaned), limits=LIMITS))
    host.close()

    started = _Started.last
    assert started.arguments == [sys.executable, "-I", "-m", "fcon_sdk.boundary", *LIMITS.arguments()]
    assert {name: started.options[name] for name in ("user", "group", "extra_groups", "umask", "cwd")} == {
        "user": 20001,
        "group": 20001,
        "extra_groups": [],
        "umask": 0o077,
        "cwd": USER.folder,
    }
    assert started.options["env"]["PYTHONPATH"] == os.path.abspath("/srv/package")
    assert started.options["env"]["HOME"] == str(USER.folder)
    assert host.pid == 4242
    assert cleaned == ["fcon-host-1", "fcon-host-1"]


class _NeverEnds(_Started):
    """A stand-in for a started host that runs on whatever is done to it."""

    def poll(self) -> None:  # pyright: ignore[reportIncompatibleMethodOverride]  # it never ends
        return None

    def wait(self, timeout: float | None = None) -> int:
        if timeout is None:
            return -9  # its thread's wait, once the kernel ends it
        raise subprocess.TimeoutExpired("host", timeout)


def test_a_host_of_a_pool_that_runs_on_after_its_kill_ends_as_killed_without_waiting_for_ever(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(subprocess, "Popen", _NeverEnds)
    stopped: list[str] = []
    host = start_host(["/srv/package"], {"PATH": "/bin"}, HostSetup(users=_pool([], stopped), limits=LIMITS))

    crash = host.ended(timeout_s=0.01)
    host.close()

    assert (crash.kind, crash.exit_status) == ("signal", -9)
    assert stopped == ["fcon-host-1 stopped"] * 2  # by its end, then by its close


def _waiting_package(folder: Path) -> Path:
    """A package folder whose own `ctypes` module would end its host at once, if a host ever imported it."""
    (folder / "ctypes.py").write_text("raise SystemExit(9)\n", encoding="utf-8")
    return folder


def _status(pid: int, name: str) -> str:
    """One line of /proc/<pid>/status, its value."""
    lines = Path(f"/proc/{pid}/status").read_text(encoding="ascii").splitlines()
    return next(line.split(":", 1)[1].strip() for line in lines if line.startswith(f"{name}:"))


def _open_files(pid: int) -> str:
    """The open files limit /proc/<pid>/limits gives, soft and hard."""
    lines = Path(f"/proc/{pid}/limits").read_text(encoding="ascii").splitlines()
    return " ".join(next(line for line in lines if line.startswith("Max open files")).split()[3:5])


@LINUX_ONLY
def test_a_host_locks_itself_down_with_its_limits_before_its_package_is_on_its_path(tmp_path: Path) -> None:
    host = start_host([str(_waiting_package(tmp_path))], setup=HostSetup(limits=HostLimits(None, None, 64)))
    try:
        deadline = time.monotonic() + 30
        while _status(host.pid, "NoNewPrivs") != "1" and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(0.5)  # a host that imported the package's `ctypes` would have ended by now

        assert host.is_running()
        assert _status(host.pid, "NoNewPrivs") == "1"
        assert _open_files(host.pid) == "64 64"
    finally:
        host.close()


@pytest.mark.skipif(sys.platform == "win32", reason="limits are POSIX's")
def test_a_load_check_sets_its_limits_before_it_imports_the_package(tmp_path: Path) -> None:
    import resource  # POSIX only: at the top it stops the tests' collection on Windows

    seen = tmp_path / "seen.txt"
    module = f"orders_{secrets.token_hex(3)}"
    (tmp_path / "site" / module).mkdir(parents=True)
    (tmp_path / "site" / module / "__init__.py").write_text(
        f"import resource\nopen({str(seen)!r}, 'w').write(str(resource.getrlimit(resource.RLIMIT_NOFILE)))\n",
        encoding="utf-8",
    )

    load_check(tmp_path / "site", module, "orders", "1.0", setup=HostSetup(limits=HostLimits(None, None, 64)))

    assert seen.read_text(encoding="utf-8") == "(64, 64)"
    assert resource.getrlimit(resource.RLIMIT_NOFILE) != (64, 64)  # the worker's own are not touched


def test_a_load_check_of_a_pool_runs_as_its_user_and_gives_it_back(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "Popen", _Started)
    cleaned: list[str] = []

    load_check(Path("/srv/site"), "orders", "orders", "1.0", setup=HostSetup(users=_pool(cleaned), limits=LIMITS))

    started = _Started.last
    assert started.arguments[:3] == [sys.executable, "-I", "-m"]
    assert started.arguments[-len(LIMITS.arguments()) :] == LIMITS.arguments()
    assert (started.options["user"], started.options["cwd"]) == (20001, USER.folder)
    assert cleaned == ["fcon-host-1", "fcon-host-1"]


def _refused(arguments: list[str], **_options: Any) -> None:
    """A process start the machine refuses."""
    raise PermissionError(1, "Operation not permitted")


def test_a_host_that_cannot_start_gives_its_pool_user_back(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "Popen", _refused)
    cleaned: list[str] = []
    pool = _pool(cleaned)

    with pytest.raises(PermissionError):
        start_host(["/srv/package"], setup=HostSetup(users=pool))

    assert pool.take() == USER
    assert cleaned == ["fcon-host-1", "fcon-host-1", "fcon-host-1"]  # taken, given back, taken again
