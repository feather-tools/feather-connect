"""What a worker starts with to run its hosts as its setup says (host-isolation, task 3.4).

The setup (`fcon_server.hosting.isolation.prepare_hosts`) reaches every process of package code a
worker starts: its pool's hosts, whose idle ones are stopped to free a pool user, and its load
checks. Its connections' tests get it from the supervisor's loop, which the database tests run.
"""

from pathlib import Path

import pytest

from fcon_sdk.boundary.lockdown import HostLimits
from fcon_server.hosting.process import HostSetup
from fcon_server.hosting.users import HostUsers, PoolUser
from fcon_server.worker import supervisor
from fcon_server.worker.load_check import Crashed
from fcon_server.worker.supervisor import WorkerSettings, host_pool, installer_of

USER = PoolUser("fcon-host-1", 20001, 20001, Path("/var/lib/fcon/hosts/fcon-host-1"))
LIMITS = HostLimits(memory_mb=4096, processes=256, open_files=1024)


def test_a_worker_runs_its_hosts_as_on_a_developers_machine_unless_set_up_otherwise() -> None:
    assert WorkerSettings().hosts.mode == "development"


def test_a_workers_pool_users_are_freed_by_stopping_an_idle_host_of_its_pool() -> None:
    users = HostUsers([USER], clean=lambda _user: None)
    settings = WorkerSettings(tasks_at_once=1, hosts=HostSetup("isolated", users, LIMITS))

    pool = host_pool({}, settings)

    assert users.make_room == pool.stop_one_idle


def test_a_workers_pool_without_users_frees_none() -> None:
    assert host_pool({}, WorkerSettings()).stop_one_idle() is False


def test_a_workers_load_checks_run_as_its_hosts_do(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[HostSetup] = []

    def load_check(_site: Path, _module: str, _package: str, _version: str, *, setup: HostSetup) -> Crashed:
        seen.append(setup)
        return Crashed("a stand-in")

    monkeypatch.setattr(supervisor, "load_check", load_check)
    settings = WorkerSettings(hosts=HostSetup(limits=LIMITS))

    installer_of(settings).load(Path("/srv/site"), "orders", "orders", "1.0")

    assert seen == [settings.hosts]
