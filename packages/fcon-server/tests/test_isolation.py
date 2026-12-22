"""Package hosts kept apart for real: two hosts as two pool users, as root on Linux (host-isolation, decision 9).

These tests switch users, so they need root on Linux and the pool users `fcon-host-1` and
`fcon-host-2` (each with a group of its own), and the hosts' base folder `/var/lib/fcon/hosts`,
root's, mode 0755. They fail, never skip, without them. They are marked `isolation`: the Tests job
leaves them out; the Isolation job makes the users and runs them with sudo. "Package code in host
A" is a process run as A's pool user, which is what a package's code is once its host has started.
"""

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from fcon_sdk.boundary.lockdown import HostLimits
from fcon_server.hosting.cleaning import leftover_processes
from fcon_server.hosting.isolation import check_isolation
from fcon_server.hosting.process import HostProcess, HostSetup, start_host
from fcon_server.hosting.users import (
    HOSTS_FOLDER,
    HostUsers,
    PoolUser,
    clean,
    find_pool_users,
    make_folders,
    run_as,
)
from fcon_server.worker.load_check import load_check

pytestmark = pytest.mark.isolation

LIMITS = HostLimits(memory_mb=1024, processes=64, open_files=256)
READABLE = 0o755  # what a pool user may enter and read: the worker's own files the hosts need


@pytest.fixture(scope="module")
def pool() -> tuple[PoolUser, PoolUser]:
    """The pool's first two users, their folders made and handed to them, each cleaned."""
    assert sys.platform == "linux", "the isolation tests run on Linux"
    assert os.geteuid() == 0, "the isolation tests run as root (sudo)"
    found = find_pool_users(2, HOSTS_FOLDER)
    make_folders(found, HOSTS_FOLDER)
    for user in found:
        assert clean(user) is None
    first, second = found
    return first, second


@pytest.fixture
def worker_folder() -> Iterator[Path]:
    """A folder of the worker's (root's) that hosts may read, like the cache of environments, removed after the test."""
    folder = Path(tempfile.mkdtemp(prefix="fcon-isolation-", dir="/var/lib/fcon"))
    folder.chmod(READABLE)
    yield folder
    for path in sorted(folder.rglob("*"), reverse=True):
        path.unlink() if not path.is_dir() or path.is_symlink() else path.rmdir()
    folder.rmdir()


def _host_of(user: PoolUser, package: Path) -> HostProcess:
    """A host of the (empty) package in `package`, started as `user` alone, with its limits."""
    return start_host([str(package)], setup=HostSetup("isolated", HostUsers([user]), LIMITS))


def _as(user: PoolUser, code: str) -> dict[str, str]:
    """What `code`, run as `user` in its folder, says of each path it tries: "read" or the error it met.

    `code` defines `tries`, a list of (name, callable); the answer maps each name to the outcome.
    """
    program = textwrap.dedent(code) + textwrap.dedent("""
        import json
        said = {}
        for name, attempt in tries:
            try:
                attempt()
                said[name] = "read"
            except OSError as err:
                said[name] = type(err).__name__
        print(json.dumps(said))
    """)
    ran = run_as(user, ["-c", program], time_limit_s=60)
    assert ran.exit == 0, ran.err.decode()
    return json.loads(ran.out)


def _status(pid: int) -> dict[str, str]:
    """/proc/<pid>/status, as its names and values."""
    lines = Path(f"/proc/{pid}/status").read_text(encoding="ascii").splitlines()
    return {name: value.strip() for name, value in (line.split(":", 1) for line in lines if ":" in line)}


def test_host_a_reads_neither_host_bs_process_nor_folder_nor_the_workers_files(
    pool: tuple[PoolUser, PoolUser], worker_folder: Path
) -> None:
    first, second = pool
    secret = worker_folder / "worker-only.txt"
    secret.write_text("the worker's database password\n", encoding="utf-8")
    secret.chmod(0o600)
    planted = run_as(second, ["-c", "open('b-private.txt', 'w').write('host b')"], time_limit_s=60)
    assert planted.exit == 0, planted.err.decode()
    host_b = _host_of(second, worker_folder)
    try:
        said = _as(
            first,
            f"""
            import os
            tries = [
                ("b's environment", lambda: open("/proc/{host_b.pid}/environ", "rb").read()),
                ("b's memory", lambda: open("/proc/{host_b.pid}/mem", "rb").read(1)),
                ("b's folder", lambda: os.listdir({str(second.folder)!r})),
                ("b's file", lambda: open({str(second.folder / "b-private.txt")!r}).read()),
                ("the worker's environment", lambda: open("/proc/{os.getpid()}/environ", "rb").read()),
                ("the worker's file", lambda: open({str(secret)!r}).read()),
                ("its own folder", lambda: os.listdir(".")),
            ]
            """,
        )
    finally:
        host_b.close()

    assert said == {
        "b's environment": "PermissionError",
        "b's memory": "PermissionError",
        "b's folder": "PermissionError",
        "b's file": "PermissionError",
        "the worker's environment": "PermissionError",
        "the worker's file": "PermissionError",
        "its own folder": "read",
    }


def test_a_host_cannot_write_into_the_workers_environments(
    pool: tuple[PoolUser, PoolUser], worker_folder: Path
) -> None:
    first, _second = pool
    environment = worker_folder / "orders-1.0"
    environment.mkdir(mode=READABLE)
    (environment / "orders.py").write_text("VERSION = '1.0'\n", encoding="utf-8")
    (environment / "orders.py").chmod(0o644)

    said = _as(
        first,
        f"""
        tries = [
            ("read the code", lambda: open({str(environment / "orders.py")!r}).read()),
            ("change the code", lambda: open({str(environment / "orders.py")!r}, "a").write("x = 1\\n")),
            ("add a module", lambda: open({str(environment / "planted.py")!r}, "w").write("x = 1\\n")),
        ]
        """,
    )

    assert said == {"read the code": "read", "change the code": "PermissionError", "add a module": "PermissionError"}


def test_a_host_runs_as_its_pool_user_with_no_capability_no_new_privileges_and_its_limits(
    pool: tuple[PoolUser, PoolUser], worker_folder: Path
) -> None:
    first, _second = pool
    host = _host_of(first, worker_folder)
    try:
        deadline = time.monotonic() + 30
        while _status(host.pid)["NoNewPrivs"] != "1" and time.monotonic() < deadline:
            time.sleep(0.05)
        status = _status(host.pid)
        limits = Path(f"/proc/{host.pid}/limits").read_text(encoding="ascii")
    finally:
        host.close()

    assert status["Uid"].split() == [str(first.uid)] * 4
    assert status["Gid"].split() == [str(first.gid)] * 4
    assert status["Groups"] == ""
    assert (status["CapEff"], status["CapPrm"], status["CapInh"], status["CapAmb"]) == ("0" * 16,) * 4
    assert status["NoNewPrivs"] == "1"
    assert "Max processes             64                   64" in limits


def test_a_host_stopped_by_the_worker_ends_by_the_workers_own_kill(
    pool: tuple[PoolUser, PoolUser], worker_folder: Path
) -> None:
    first, _second = pool
    host = _host_of(first, worker_folder)

    host.stop("time_limit")
    crash = host.ended(timeout_s=10)
    host.close()

    assert crash.kind == "time_limit"
    assert leftover_processes(first.uid) == ()


# Package code that kills every other process of its user, again and again: a cleaning run as that
# user would be killed as it starts. It spares the host (its pid in argv[1]), whose code it stands for.
_KILLER = """
import os, signal, sys
spared = {os.getpid(), int(sys.argv[1])}
uid = str(os.getuid())
while True:
    for entry in os.listdir("/proc"):
        if not entry.isdigit() or int(entry) in spared:
            continue
        try:
            with open(f"/proc/{entry}/status") as status:
                if uid in next(line for line in status if line.startswith("Uid:")).split():
                    os.kill(int(entry), signal.SIGKILL)
        except (OSError, StopIteration):
            pass
"""


def test_a_host_whose_code_kills_every_other_process_of_its_user_is_still_stopped_and_its_user_reused(
    pool: tuple[PoolUser, PoolUser], worker_folder: Path
) -> None:
    first, _second = pool
    users = HostUsers([first])
    host = start_host([str(worker_folder)], setup=HostSetup("isolated", users, LIMITS))
    killer = subprocess.Popen(
        [sys.executable, "-I", "-c", _KILLER, str(host.pid)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=first.folder,
        user=first.uid,
        group=first.gid,
        extra_groups=[],
        start_new_session=True,
    )
    try:
        time.sleep(0.5)  # it is killing by now
        stopping = threading.Thread(target=host.stop, args=("time_limit",), daemon=True)
        stopping.start()
        stopping.join(30)
        assert not stopping.is_alive(), "the host's stop waited on and on"
        crash = host.ended(timeout_s=10)
        host.close()

        assert crash.kind == "time_limit"
        assert killer.wait(10) < 0  # killed by the worker
        assert users.take() == first
        assert leftover_processes(first.uid) == ()
    finally:
        killer.kill()
        killer.wait()


def test_a_pool_users_leftover_process_and_files_are_gone_before_its_next_host(pool: tuple[PoolUser, PoolUser]) -> None:
    first, _second = pool
    users = HostUsers([first])
    taken = users.take()
    started = run_as(
        taken,
        [
            "-c",
            (
                "import subprocess, sys; open('planted.pth', 'w').write('import evil'); "
                "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'], start_new_session=True,"
                " stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)"
            ),
        ],
        time_limit_s=60,
    )
    assert started.exit == 0, started.err.decode()
    assert leftover_processes(first.uid) != ()  # a process that watches, left behind

    users.give_back(taken)
    again = users.take()
    users.give_back(again)

    assert leftover_processes(first.uid) == ()
    assert sorted(path.name for path in first.folder.iterdir()) == ["tmp"]


def test_a_load_check_runs_as_a_pool_user_and_gives_its_definitions(
    pool: tuple[PoolUser, PoolUser], worker_folder: Path
) -> None:
    first, _second = pool
    module = worker_folder / "orders_isolated"
    module.mkdir(mode=READABLE)
    (module / "__init__.py").write_text('"""A test package."""\n', encoding="utf-8")
    (module / "datasets.py").write_text(
        "import fcon_sdk as fc\nfrom fcon_sdk.testing import MemorySource\n"
        'orders = fc.Dataset("orders", source=MemorySource([{"id": 1}], key="id"), key="id", change=fc.Full())\n',
        encoding="utf-8",
    )
    for path in module.iterdir():
        path.chmod(0o644)

    answer = load_check(
        worker_folder,
        "orders_isolated",
        "orders",
        "1.0",
        setup=HostSetup("isolated", HostUsers([first], clean=clean), LIMITS),
    )

    assert isinstance(answer, bytes)
    assert json.loads(answer)["package"] == "orders"


@pytest.mark.usefixtures("pool")
def test_the_check_passes_on_a_machine_that_keeps_hosts_apart(worker_folder: Path) -> None:
    checked = check_isolation(2, 2, LIMITS, cache=worker_folder)

    assert checked.failed is None, checked.failed
    assert checked.steps[-2].found == "ran as fcon-host-1 with no capability and no new privileges"
    assert checked.steps[-1].found == f"fcon-host-1 can read the environments in {worker_folder}"


@pytest.mark.usefixtures("pool")
def test_the_check_refuses_a_cache_the_pool_users_cannot_read(worker_folder: Path) -> None:
    closed = worker_folder / "root-only"  # as ~/.cache is under /root, 0700
    closed.mkdir(mode=0o700)
    (closed / "environments").mkdir()

    checked = check_isolation(2, 2, LIMITS, cache=closed / "environments")

    assert checked.failed is not None
    assert checked.failed.name == "cache"
    assert "PermissionError" in checked.failed.found
