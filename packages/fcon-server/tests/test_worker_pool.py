"""A worker's hosts: a pool of single-task hosts per package version (engine-workers, design decision 3).

A task takes a host of its version, warm when one is idle; when the task ends the host goes back
to the pool, unless it crashed or was killed. A worker has at most its tasks at once hosts; idle
hosts stop with the worker, and a host never serves two tenants. These tests start real hosts of one small package.
"""

import secrets
from pathlib import Path

import pytest

from fcon_sdk.boundary.lockdown import HostLimits
from fcon_server.worker import pool as pool_module
from fcon_server.hosting.process import HostSetup
from fcon_server.worker.heartbeats import Hosted
from fcon_server.worker.hosts import Host, HostedCode, start_host
from fcon_server.worker.pool import HostPool, NoFreeSlotError

DATASETS = """
import fcon_sdk as fc
from fcon_sdk.testing import MemorySource

orders = fc.Dataset("orders", source=MemorySource([{"id": 1}], key="id"), key="id", change=fc.Full())
"""

ORDERS_1, ORDERS_2 = Hosted("orders", "1.0"), Hosted("orders", "2.0")
TENANT_A, TENANT_B = "tenant-a", "tenant-b"


@pytest.fixture
def code_of(tmp_path: Path) -> dict[Hosted, HostedCode]:
    """The code of orders 1.0 and 2.0: one small package, written once, hosted as either version."""
    module = f"orders_{secrets.token_hex(3)}"
    (tmp_path / module).mkdir()
    (tmp_path / module / "__init__.py").write_text('"""A test package."""\n', encoding="utf-8")
    (tmp_path / module / "datasets.py").write_text(DATASETS, encoding="utf-8")
    return {each: HostedCode(each, tmp_path, module) for each in (ORDERS_1, ORDERS_2)}


def test_a_host_given_back_is_taken_by_the_next_task_of_its_version(code_of: dict[Hosted, HostedCode]):
    pool = HostPool(code_of, size=2)
    first = pool.take(TENANT_A, ORDERS_1)

    pool.give_back(TENANT_A, ORDERS_1, first)
    second = pool.take(TENANT_A, ORDERS_1)
    pool.give_back(TENANT_A, ORDERS_1, second)
    pool.stop_all()

    assert second is first


def test_a_host_never_serves_a_second_tenant(code_of: dict[Hosted, HostedCode]):
    pool = HostPool(code_of, size=2)
    theirs = pool.take(TENANT_A, ORDERS_1)
    pool.give_back(TENANT_A, ORDERS_1, theirs)

    other = pool.take(TENANT_B, ORDERS_1)
    pool.give_back(TENANT_B, ORDERS_1, other)
    pool.stop_all()

    assert other is not theirs


def test_a_stopped_host_is_never_taken_again(code_of: dict[Hosted, HostedCode]):
    pool = HostPool(code_of, size=2)
    stopped = pool.take(TENANT_A, ORDERS_1)
    stopped.stop("time_limit")

    pool.give_back(TENANT_A, ORDERS_1, stopped)
    taken = pool.take(TENANT_A, ORDERS_1)
    pool.give_back(TENANT_A, ORDERS_1, taken)
    pool.stop_all()

    assert taken is not stopped


def test_a_full_pool_stops_an_idle_host_of_another_version_to_start_one(code_of: dict[Hosted, HostedCode]):
    pool = HostPool(code_of, size=1)
    first = pool.take(TENANT_A, ORDERS_1)
    pool.give_back(TENANT_A, ORDERS_1, first)

    other = pool.take(TENANT_A, ORDERS_2)
    stopped = first.is_spent
    pool.give_back(TENANT_A, ORDERS_2, other)
    pool.stop_all()

    assert stopped


def test_idle_hosts_stop_with_the_worker(code_of: dict[Hosted, HostedCode]):
    pool = HostPool(code_of, size=2)
    host = pool.take(TENANT_A, ORDERS_1)
    pool.give_back(TENANT_A, ORDERS_1, host)

    pool.stop_all()

    assert host.is_spent


def test_an_idle_host_that_died_between_tasks_is_not_taken(code_of: dict[Hosted, HostedCode]):
    pool = HostPool(code_of, size=2)
    died = pool.take(TENANT_A, ORDERS_1)
    pool.give_back(TENANT_A, ORDERS_1, died)
    died.process.stop("worker_stopping")  # as an out-of-memory kill would, from outside

    taken = pool.take(TENANT_A, ORDERS_1)
    pool.give_back(TENANT_A, ORDERS_1, taken)
    pool.stop_all()

    assert taken is not died


def test_a_host_that_fails_to_start_gives_its_slot_back(
    code_of: dict[Hosted, HostedCode], monkeypatch: pytest.MonkeyPatch
):
    pool = HostPool(code_of, size=1)

    def refuse(_code: HostedCode, _setup: HostSetup) -> None:
        raise OSError("too many open files")

    monkeypatch.setattr(pool_module, "start_host", refuse)
    with pytest.raises(OSError):
        pool.take(TENANT_A, ORDERS_1)
    monkeypatch.undo()
    host = pool.take(TENANT_A, ORDERS_2)
    pool.give_back(TENANT_A, ORDERS_2, host)
    pool.stop_all()

    assert host.is_spent


# Starting a host ahead of its first task (package-switch, design decision 3).


def test_a_host_started_ahead_is_taken_by_its_versions_first_task(code_of: dict[Hosted, HostedCode]):
    pool = HostPool(code_of, size=2)

    started = pool.start_idle(TENANT_A, code_of[ORDERS_2])
    taken = pool.take(TENANT_A, ORDERS_2)
    pool.give_back(TENANT_A, ORDERS_2, taken)
    pool.stop_all()

    assert taken is started


def test_a_host_started_ahead_in_a_full_pool_stops_an_idle_host(code_of: dict[Hosted, HostedCode]):
    pool = HostPool(code_of, size=1)
    idle = pool.take(TENANT_A, ORDERS_1)
    pool.give_back(TENANT_A, ORDERS_1, idle)

    started = pool.start_idle(TENANT_A, code_of[ORDERS_2])
    pool.stop_all()

    assert idle.is_spent
    assert started.is_spent  # stopped with the worker


def test_a_pool_whose_hosts_are_all_busy_has_no_free_slot(code_of: dict[Hosted, HostedCode]):
    pool = HostPool(code_of, size=1)
    busy = pool.take(TENANT_A, ORDERS_1)

    with pytest.raises(NoFreeSlotError, match="no free host slot"):
        pool.start_idle(TENANT_A, code_of[ORDERS_2])

    pool.give_back(TENANT_A, ORDERS_1, busy)
    pool.stop_all()


def test_new_code_stops_the_idle_hosts_of_versions_no_longer_hosted(code_of: dict[Hosted, HostedCode]):
    pool = HostPool(code_of, size=2)
    old = pool.take(TENANT_A, ORDERS_1)
    pool.give_back(TENANT_A, ORDERS_1, old)

    pool.replace_code({ORDERS_2: code_of[ORDERS_2]})

    assert old.is_spent
    assert list(pool.code_of) == [ORDERS_2]
    pool.stop_all()


def test_a_host_given_back_after_its_version_was_dropped_is_stopped(code_of: dict[Hosted, HostedCode]):
    pool = HostPool(code_of, size=2)
    running = pool.take(TENANT_A, ORDERS_1)
    pool.replace_code({ORDERS_2: code_of[ORDERS_2]})

    pool.give_back(TENANT_A, ORDERS_1, running)

    assert running.is_spent
    pool.stop_all()


# Freeing a pool user (host-isolation, design decision 4).


def test_an_idle_host_is_stopped_to_free_its_pool_user(code_of: dict[Hosted, HostedCode]):
    pool = HostPool(code_of, size=2)
    idle = pool.take(TENANT_A, ORDERS_1)
    pool.give_back(TENANT_A, ORDERS_1, idle)

    stopped = pool.stop_one_idle()
    taken = pool.take(TENANT_A, ORDERS_1)
    pool.give_back(TENANT_A, ORDERS_1, taken)
    pool.stop_all()

    assert stopped
    assert idle.is_spent
    assert taken is not idle


def test_a_pool_with_no_idle_host_has_none_to_stop(code_of: dict[Hosted, HostedCode]):
    pool = HostPool(code_of, size=1)
    busy = pool.take(TENANT_A, ORDERS_1)

    stopped = pool.stop_one_idle()
    still_running = not busy.is_spent
    pool.give_back(TENANT_A, ORDERS_1, busy)
    pool.stop_all()

    assert not stopped
    assert still_running


def test_the_pool_starts_its_hosts_as_its_setup_says(
    code_of: dict[Hosted, HostedCode], monkeypatch: pytest.MonkeyPatch
):
    setup = HostSetup(limits=HostLimits(memory_mb=None, processes=None, open_files=64))
    started: list[HostSetup] = []

    def start(code: HostedCode, given: HostSetup) -> Host:
        started.append(given)
        return start_host(code, given)

    monkeypatch.setattr(pool_module, "start_host", start)
    pool = HostPool(code_of, size=1, setup=setup)
    host = pool.take(TENANT_A, ORDERS_1)
    pool.give_back(TENANT_A, ORDERS_1, host)
    pool.stop_all()

    assert started == [setup]
