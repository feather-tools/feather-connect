"""`fcon worker --check-isolation`: whether this machine lets a worker keep its package hosts apart (host-isolation, decision 1).

The owner runs it on the deployment host first. It prints each step a worker needs as `ok` or
`no`, and stops at the first that fails, through the error helper (exit 2): why, what to do, and
how to run hosts unisolated on purpose. The steps' looks at the machine are the server's
(`fcon_server.hosting.isolation`), replaced here by a stand-in; one run is real.
"""

from collections.abc import Callable
from pathlib import Path

import pytest

from fcon_cli import worker as worker_command
from fcon_sdk.boundary.lockdown import HostLimits
from fcon_server.hosting import isolation
from fcon_server.hosting.isolation import Checked, Step
from fcon_server.hosting.users import PoolUser
from fcon_server.worker.supervisor import WorkerSettings

type Fcon = Callable[..., tuple[int, str]]  # the `fcon` fixture (conftest.py)

PASSED = (
    Step("Linux", True, "this machine runs Linux"),
    Step("root", True, "the worker runs as root"),
)
USER = PoolUser("fcon-host-1", 20001, 20001, Path("/var/lib/fcon/hosts/fcon-host-1"))


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[tuple[int | None, int, HostLimits, Path]]:
    """What the check was asked about (the pool's size, the tasks at once, the limits, the cache); no .env, no pool setting."""
    monkeypatch.chdir(tmp_path)
    for name in ("FCON_HOST_USERS", "FCON_WORKER_TASKS", "FCON_WORKER_CACHE"):
        monkeypatch.delenv(name, raising=False)
    calls: list[tuple[int | None, int, HostLimits, Path]] = []
    return calls


def _answering(
    monkeypatch: pytest.MonkeyPatch, checked: Checked, calls: list[tuple[int | None, int, HostLimits, Path]]
) -> None:
    """Has the check give `checked`, recording what it was asked."""

    def check(pool_size: int | None, tasks_at_once: int, limits: HostLimits, *, cache: Path) -> Checked:
        calls.append((pool_size, tasks_at_once, limits, cache))
        return checked

    monkeypatch.setattr(worker_command, "check_isolation", check)


def test_a_machine_that_passes_every_step_says_hosts_can_run_isolated(
    fcon: Fcon, monkeypatch: pytest.MonkeyPatch, asked: list[tuple[int | None, int, HostLimits, Path]]
) -> None:
    _answering(monkeypatch, Checked(PASSED, (USER,)), asked)

    code, output = fcon("worker", "--check-isolation")

    assert code == 0
    assert output.splitlines() == [
        "ok  Linux: this machine runs Linux",
        "ok  root: the worker runs as root",
        "Package hosts can run isolated on this machine.",
    ]


def test_a_failed_step_is_named_with_what_to_do_and_how_to_run_hosts_unisolated_on_purpose(
    fcon: Fcon, monkeypatch: pytest.MonkeyPatch, asked: list[tuple[int | None, int, HostLimits, Path]]
) -> None:
    failed = Step("rights", False, "the worker lacks CAP_SETUID", "Give the worker's container CAP_SETUID.")
    _answering(monkeypatch, Checked((*PASSED, failed), ()), asked)

    code, output = fcon("worker", "--check-isolation")

    assert code == 2
    lines = output.splitlines()
    assert lines[:3] == [
        "ok  Linux: this machine runs Linux",
        "ok  root: the worker runs as root",
        "no  rights: the worker lacks CAP_SETUID",
    ]
    assert lines[3] == (
        "error: Package hosts can't run isolated on this machine: "
        'the step "rights" failed: the worker lacks CAP_SETUID.'
    )
    assert "  Give the worker's container CAP_SETUID." in lines
    assert any("FCON_HOSTS_UNISOLATED=on" in line and "database password" in line for line in lines)


def test_the_check_is_asked_about_the_pool_and_the_tasks_the_settings_give(
    fcon: Fcon, monkeypatch: pytest.MonkeyPatch, asked: list[tuple[int | None, int, HostLimits, Path]]
) -> None:
    _answering(monkeypatch, Checked(PASSED, (USER,)), asked)
    monkeypatch.setenv("FCON_HOST_USERS", "8")
    monkeypatch.setenv("FCON_WORKER_TASKS", "2")

    fcon("worker", "--check-isolation")

    assert asked == [
        (8, 2, HostLimits(memory_mb=4096, processes=256, open_files=1024), Path("/var/cache/fcon/environments"))
    ]


def test_the_check_is_asked_about_the_cache_the_settings_give(
    fcon: Fcon, monkeypatch: pytest.MonkeyPatch, asked: list[tuple[int | None, int, HostLimits, Path]]
) -> None:
    _answering(monkeypatch, Checked(PASSED, (USER,)), asked)
    monkeypatch.setenv("FCON_HOST_USERS", "8")
    monkeypatch.setenv("FCON_WORKER_TASKS", "2")
    monkeypatch.setenv("FCON_WORKER_CACHE", "/srv/fcon/environments")

    fcon("worker", "--check-isolation")

    assert [each[3] for each in asked] == [Path("/srv/fcon/environments")]


@pytest.mark.usefixtures("asked")
def test_a_pool_size_that_is_not_a_number_is_a_settings_mistake(fcon: Fcon, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FCON_HOST_USERS", "eight")

    code, output = fcon("worker", "--check-isolation")

    assert code == 2
    assert "FCON_HOST_USERS is not a number of host users: eight." in output


@pytest.mark.usefixtures("asked")
def test_the_check_on_a_machine_without_a_pool_says_which_step_failed(fcon: Fcon) -> None:
    code, output = fcon("worker", "--check-isolation")

    assert code == 2
    assert "Package hosts can't run isolated on this machine" in output
    assert "FCON_HOSTS_UNISOLATED=on" in output


def test_a_worker_that_cannot_keep_its_hosts_apart_refuses_to_start_before_reaching_the_database(
    fcon: Fcon, monkeypatch: pytest.MonkeyPatch, asked: list[tuple[int | None, int, HostLimits, Path]]
) -> None:
    failed = Step("root", False, "the worker runs as uid 10001, not root", "Run the worker's container as root.")

    def check(*_arguments: object, **_options: object) -> Checked:
        return Checked((*PASSED[:1], failed), ())

    monkeypatch.setattr(isolation, "check_isolation", check)
    monkeypatch.setenv("FCON_HOST_USERS", "2")
    monkeypatch.setenv("FCON_WORKER_TASKS", "2")
    monkeypatch.setenv("FCON_DATABASE_URL", "postgresql://worker@127.0.0.1:1/none")  # never reached

    code, output = fcon("worker")

    assert code == 2
    assert 'Package hosts can\'t run isolated on this machine: the step "root" failed' in output
    assert "FCON_HOSTS_UNISOLATED=on" in output
    assert asked == []


def test_a_worker_with_no_pool_starts_with_its_hosts_as_on_a_developers_machine() -> None:
    assert worker_command.prepared(WorkerSettings()).hosts.mode == "development"
