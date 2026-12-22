"""The isolation check: the steps a worker needs to keep its hosts apart, each passed or not (host-isolation, decision 1).

`fcon worker --check-isolation` prints them, and a production worker runs the same steps when it
starts. Here each step's look at the machine is replaced by a stand-in, so every answer is seen
on any machine; the isolation tests run them for real, as root, with the pool's users.
"""

import json
import os
import stat
import sys
import threading
from pathlib import Path
from typing import cast

import pytest

from fcon_sdk.boundary.lockdown import CAP_CHOWN, CAP_KILL, CAP_SETGID, CAP_SETPCAP, CAP_SETUID, HostLimits
from fcon_server.hosting import isolation
from fcon_server.hosting.isolation import KEPT_RIGHTS, IsolationRefusedError, check_isolation, prepare_hosts
from fcon_server.hosting.users import HostUsers, PoolError, PoolUser, Ran

LIMITS = HostLimits(memory_mb=4096, processes=256, open_files=1024)
USERS = (PoolUser("fcon-host-1", 20001, 20001, Path("/var/lib/fcon/hosts/fcon-host-1")),)
CACHE = Path("/var/cache/fcon/environments")  # never touched: the pool user's look at it is a stand-in
REPORT: dict[str, object] = {"uid": 20001, "gid": 20001, "groups": [], "capabilities": [], "no_new_privileges": True}


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    """A machine where every step passes; a test changes one of its answers.

    Keys: platform, euid, held (capabilities), users (or a PoolError), folders (a PoolError or
    None), cleaning (why it failed, or None), probe (what the test host ran to, a `Ran`), listing
    (what the pool user's look at the cache ran to, a `Ran`).
    """
    answers: dict[str, object] = {
        "platform": "linux",
        "euid": 0,
        "held": frozenset({CAP_SETUID, CAP_SETGID, CAP_CHOWN, CAP_KILL, CAP_SETPCAP}),
        "users": USERS,
        "folders": None,
        "cleaning": None,
        "probe": Ran(0, json.dumps(REPORT).encode(), b""),
        "listing": Ran(0, b"", b""),
    }

    def find_pool_users(count: int, base: Path) -> tuple[PoolUser, ...]:
        found = answers["users"]
        if isinstance(found, PoolError):
            raise found
        assert isinstance(found, tuple)
        return found[:count]  # pyright: ignore[reportUnknownVariableType]

    def make_folders(_users: tuple[PoolUser, ...], _base: Path) -> None:
        failure = answers["folders"]
        if isinstance(failure, PoolError):
            raise failure

    monkeypatch.setattr(isolation, "_platform", lambda: answers["platform"])
    monkeypatch.setattr(os, "geteuid", lambda: answers["euid"], raising=False)  # none on Windows
    monkeypatch.setattr(isolation, "held_capabilities", lambda: answers["held"])
    monkeypatch.setattr(isolation, "find_pool_users", find_pool_users)
    monkeypatch.setattr(isolation, "make_folders", make_folders)

    def clean(_user: PoolUser) -> str | None:
        return cast(str | None, answers["cleaning"])

    def run_as(_user: PoolUser, arguments: list[str], **_options: object) -> object:
        return answers["listing" if arguments[0] == "-c" else "probe"]

    def host_users(users: tuple[PoolUser, ...]) -> HostUsers:
        """The worker's pool, cleaning and stopping as this machine answers, never as a real user."""
        return HostUsers(users, clean=clean, stop=lambda _user: None)

    monkeypatch.setattr(isolation, "clean", clean)
    monkeypatch.setattr(isolation, "run_as", run_as)
    monkeypatch.setattr(isolation, "HostUsers", host_users)
    return answers


@pytest.mark.usefixtures("machine")
def test_a_machine_that_allows_every_step_can_run_hosts_isolated() -> None:
    checked = check_isolation(1, 1, LIMITS, cache=CACHE)

    assert checked.failed is None
    assert [step.name for step in checked.steps] == [
        "Linux",
        "root",
        "rights",
        "pool users",
        "tasks at once",
        "folders",
        "test host",
        "cache",
    ]
    assert all(step.passed for step in checked.steps)
    assert checked.users == USERS
    assert checked.steps[-2].found == "ran as fcon-host-1 with no capability and no new privileges"
    assert checked.steps[-1].found == f"fcon-host-1 can read the environments in {CACHE}"


def test_the_rights_a_worker_keeps_are_switching_user_and_group_handing_a_folder_over_and_killing() -> None:
    assert frozenset({CAP_SETUID, CAP_SETGID, CAP_CHOWN, CAP_KILL}) == KEPT_RIGHTS


@pytest.mark.parametrize(
    ("answer", "value", "step", "found", "fix"),
    [
        ("platform", "darwin", "Linux", "this machine runs darwin", "Run the worker on Linux"),
        ("euid", 10001, "root", "the worker runs as uid 10001", 'user: "0:0"'),
        ("held", frozenset({CAP_SETUID}), "rights", "the worker lacks CAP_SETGID, CAP_CHOWN, CAP_KILL", "cap_add"),
        ("users", PoolError("there is no user fcon-host-1"), "pool users", "there is no user fcon-host-1", "image"),
        ("folders", PoolError("others can write to it"), "folders", "others can write to it", "/var/lib/fcon/hosts"),
        ("cleaning", "it ended with 1", "test host", "cleaning fcon-host-1 failed: it ended with 1", "security"),
    ],
)
def test_the_check_stops_at_the_first_step_that_fails_saying_why_and_what_to_do(
    machine: dict[str, object], answer: str, value: object, step: str, found: str, fix: str
) -> None:
    machine[answer] = value

    checked = check_isolation(1, 1, LIMITS, cache=CACHE)

    assert checked.failed is not None
    assert checked.steps[-1] is checked.failed
    assert (checked.failed.name, checked.failed.passed) == (step, False)
    assert found in checked.failed.found
    assert fix in checked.failed.fix


@pytest.mark.usefixtures("machine")
def test_a_machine_without_a_pool_is_a_developers() -> None:
    checked = check_isolation(None, 1, LIMITS, cache=CACHE)

    assert checked.failed is not None
    assert checked.failed.name == "pool users"
    assert "FCON_HOST_USERS is not set" in checked.failed.found


def test_more_tasks_at_once_than_pool_users_fails_the_check(machine: dict[str, object]) -> None:
    machine["users"] = USERS * 2

    checked = check_isolation(2, 4, LIMITS, cache=CACHE)

    assert checked.failed is not None
    assert checked.failed.name == "tasks at once"
    assert checked.failed.found == "FCON_WORKER_TASKS is 4, more than the pool's 2 users"
    assert "FCON_WORKER_TASKS to 2 or fewer" in checked.failed.fix


@pytest.mark.parametrize(
    ("ran", "found"),
    [
        (Ran(None, b"", b""), "the test host did not end within 60 s"),
        (Ran(1, b"", b"PermissionError: [Errno 1] Operation not permitted\n"), "Operation not permitted"),
        (Ran(0, b"not json", b""), "the test host's answer was not understood"),
        (Ran(0, json.dumps({**REPORT, "uid": 0}).encode(), b""), "ran as uid 0, not fcon-host-1"),
        (Ran(0, json.dumps({**REPORT, "capabilities": [7]}).encode(), b""), "still held capabilities [7]"),
        (Ran(0, json.dumps({**REPORT, "no_new_privileges": False}).encode(), b""), "could gain privileges"),
        (Ran(0, json.dumps({**REPORT, "groups": [0]}).encode(), b""), "kept the groups [0]"),
    ],
)
def test_a_test_host_that_did_not_run_apart_fails_the_check(machine: dict[str, object], ran: Ran, found: str) -> None:
    machine["probe"] = ran

    checked = check_isolation(1, 1, LIMITS, cache=CACHE)

    assert checked.failed is not None
    assert checked.failed.name == "test host"
    assert found in checked.failed.found


@pytest.mark.parametrize(
    ("ran", "found"),
    [
        (
            Ran(1, b"", b"PermissionError: [Errno 13] Permission denied: '/root/.cache/fcon/environments'\n"),
            "fcon-host-1 can't read the environments: PermissionError: [Errno 13] Permission denied",
        ),
        (Ran(None, b"", b""), "fcon-host-1's look at the environments did not end within 60 s"),
    ],
)
def test_a_cache_a_pool_user_cannot_read_fails_the_check(machine: dict[str, object], ran: Ran, found: str) -> None:
    machine["listing"] = ran

    checked = check_isolation(1, 1, LIMITS, cache=CACHE)

    assert checked.failed is not None
    assert checked.failed.name == "cache"
    assert found in checked.failed.found
    assert "FCON_WORKER_CACHE" in checked.failed.fix


@pytest.mark.usefixtures("machine")
def test_a_test_host_that_could_not_start_fails_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(_user: PoolUser, _arguments: list[str], **_: object) -> Ran:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(isolation, "run_as", refused)

    checked = check_isolation(1, 1, LIMITS, cache=CACHE)

    assert checked.failed is not None
    assert "the test host could not start: [Errno 1] Operation not permitted" in checked.failed.found


# The worker's start: its mode, the same steps, its own rights dropped, or its refusal (task 3.4).


@pytest.fixture
def cache(tmp_path: Path) -> Path:
    """The worker's cache of environments, not made yet."""
    return tmp_path / "environments"


@pytest.fixture
def kept(monkeypatch: pytest.MonkeyPatch) -> list[frozenset[int]]:
    """The rights the worker kept, each time it dropped the others, instead of dropping them."""
    calls: list[frozenset[int]] = []
    monkeypatch.setattr(isolation, "keep_only", calls.append)
    monkeypatch.setattr(isolation, "_threads_running", lambda: 1)  # as at a worker's start; a test run has others
    return calls


@pytest.mark.usefixtures("machine")
def test_a_worker_with_no_pool_runs_its_hosts_as_on_a_developers_machine(
    kept: list[frozenset[int]], cache: Path
) -> None:
    setup = prepare_hosts(None, unisolated=False, tasks_at_once=4, limits=LIMITS, cache=cache)

    assert (setup.mode, setup.users, setup.limits) == ("development", None, LIMITS)
    assert kept == []


@pytest.mark.usefixtures("machine")
def test_a_worker_whose_machine_passes_every_step_runs_its_hosts_isolated_with_four_rights(
    kept: list[frozenset[int]], cache: Path
) -> None:
    setup = prepare_hosts(1, unisolated=False, tasks_at_once=1, limits=LIMITS, cache=cache)

    assert (setup.mode, setup.limits) == ("isolated", LIMITS)
    assert setup.users is not None
    assert setup.users.take() == USERS[0]
    assert kept == [KEPT_RIGHTS]


def test_a_worker_whose_machine_fails_a_step_refuses_to_start_naming_it(
    machine: dict[str, object], kept: list[frozenset[int]], cache: Path
) -> None:
    machine["euid"] = 10001

    with pytest.raises(IsolationRefusedError) as refused:
        prepare_hosts(1, unisolated=False, tasks_at_once=1, limits=LIMITS, cache=cache)

    assert refused.value.step.name == "root"
    assert kept == []


def test_a_worker_told_to_run_its_hosts_unisolated_does_so_without_the_steps(
    machine: dict[str, object], kept: list[frozenset[int]], caplog: pytest.LogCaptureFixture, cache: Path
) -> None:
    machine["euid"] = 10001

    setup = prepare_hosts(2, unisolated=True, tasks_at_once=2, limits=LIMITS, cache=cache)

    assert (setup.mode, setup.users) == ("unisolated", None)
    assert kept == []
    assert "package hosts run unisolated (FCON_HOSTS_UNISOLATED): package code can read" in caplog.text


@pytest.mark.usefixtures("machine")
@pytest.mark.parametrize("unisolated", [False, True])
def test_a_worker_with_more_tasks_at_once_than_pool_users_refuses_to_start_even_unisolated(
    unisolated: bool, cache: Path
) -> None:
    with pytest.raises(IsolationRefusedError) as refused:
        prepare_hosts(2, unisolated=unisolated, tasks_at_once=4, limits=LIMITS, cache=cache)

    assert refused.value.step.name == "tasks at once"
    assert refused.value.step.found == "FCON_WORKER_TASKS is 4, more than the pool's 2 users"


@pytest.mark.skipif(sys.platform == "win32", reason="folders' modes are POSIX's")
@pytest.mark.usefixtures("machine", "kept")
def test_a_worker_starting_isolated_opens_the_environments_already_in_its_cache_to_every_host(
    cache: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    cache.mkdir()
    (cache / ("a" * 64)).mkdir(mode=0o700)  # built by an earlier worker, for itself alone
    (cache / ("b" * 64)).mkdir(mode=0o700)
    (cache / "note").write_text("")
    (cache / "note").chmod(0o600)
    outside = cache.parent / "outside"
    outside.mkdir(mode=0o700)
    (cache / ("c" * 64)).symlink_to(outside)
    refuse = cache / ("b" * 64)
    real_chmod = Path.chmod

    def chmod(path: Path, mode: int, *, follow_symlinks: bool = True) -> None:
        if path == refuse:
            raise PermissionError(1, "Operation not permitted")
        real_chmod(path, mode, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "chmod", chmod)

    prepare_hosts(1, unisolated=False, tasks_at_once=1, limits=LIMITS, cache=cache)

    assert stat.S_IMODE((cache / ("a" * 64)).stat().st_mode) == 0o755
    assert stat.S_IMODE((cache / "note").stat().st_mode) == 0o600  # not an environment: left as it is
    assert stat.S_IMODE(outside.stat().st_mode) == 0o700  # a link is never followed
    assert f"the environment {'b' * 64} stays closed to package hosts: [Errno 1] Operation not permitted" in (
        caplog.text
    )


@pytest.mark.usefixtures("machine")
def test_a_worker_with_another_thread_running_never_drops_its_rights_for_one_thread_alone(
    kept: list[frozenset[int]], cache: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(isolation, "_threads_running", lambda: 2)  # capset acts on the calling thread alone

    with pytest.raises(AssertionError, match="one thread"):
        prepare_hosts(1, unisolated=False, tasks_at_once=1, limits=LIMITS, cache=cache)
    assert kept == []


def test_the_threads_running_are_this_process_s_own() -> None:
    assert isolation._threads_running() == threading.active_count()  # pyright: ignore[reportPrivateUsage]
