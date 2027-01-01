"""`fcon worker --package <dir>` and `fcon workers [--json]` (running-work; engine-workers, design decisions 3 and 6).

A worker checks each package folder's code against the catalog before it starts, refusing through
the error helper (exit 2); it runs until a stop signal, then exits 0. `fcon workers` lists the
workers and the versions no live worker hosts. They act in the tenant `default`.
"""

import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest
from database_kit import free_the_scheduler, upgraded_for_tests
from psycopg.types.json import Jsonb

from fcon_cli import worker as worker_command
from fcon_cli.settings import DatabaseSettings
from fcon_server.engine.leader import Leadership
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.hosting.process import HostSetup
from fcon_server.store.clock import FixedClock, SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.tables import CATALOG_ENTRY, PACKAGE_VERSION, PARTITION
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role
from fcon_server.worker.code import code_checksum
from fcon_server.worker.heartbeats import Hosted, start_worker
from fcon_server.worker.listing import list_workers
from fcon_server.worker.supervisor import WorkerSettings

pytestmark = pytest.mark.database

type Fcon = Callable[..., tuple[int, str]]  # the `fcon` fixture (conftest.py)

DEFAULT = Context("default", "system:test", "test-1")
WITHIN_S = 60  # a worker's start: its code read in a process of its own


@pytest.fixture
def database(empty_database_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[str]:
    """An upgraded database of the test's own, named by FCON_DATABASE_URL; no .env."""
    upgraded_for_tests(empty_database_url)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FCON_DATABASE_URL", empty_database_url)
    yield empty_database_url


PYPROJECT = """[project]
name = "orders"
version = "1.0"
"""

DATASETS = """
import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination, MemorySource

orders = fc.Dataset("orders", source=MemorySource([{"id": 1}], key="id"), key="id", change=fc.Full())
flow = fc.Flow("orders-copy", orders, to=[MemoryDestination("orders-copy-destination")])
"""


def store_on(database_url: str) -> Store:
    return Store(OneConnectionEach(database_url, "fcon-test"), SystemClock(), new_id)


def package_folder(parent: Path) -> Path:
    """The package orders 1.0, laid out as `fcon new` lays out a project, with one dataset and its flow."""
    folder = parent / "orders-1.0"
    (folder / "src" / "orders").mkdir(parents=True)
    (folder / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")
    (folder / "fcon.toml").write_text("contract = 1\n", encoding="utf-8")
    (folder / "src" / "orders" / "__init__.py").write_text('"""orders."""\n', encoding="utf-8")
    (folder / "src" / "orders" / "datasets.py").write_text(DATASETS, encoding="utf-8")
    return folder


def recorded(database_url: str, checksum: str) -> None:
    """The package orders 1.0, recorded in the default tenant's catalog with that checksum."""
    with store_on(database_url).transaction(DEFAULT) as tx:
        tx.insert(PACKAGE_VERSION, {"package": "orders", "version": "1.0", "checksum": checksum})


def test_the_list_of_workers_as_json_shows_each_worker_and_what_it_hosts(database: str, fcon: Fcon):
    worker_id = start_worker(store_on(database), DEFAULT, "0.0.0", (Hosted("orders", "1.0"),))

    code, output = fcon("workers", "--json")

    listing = json.loads(output)
    [worker] = listing["workers"]
    assert code == 0
    assert (worker["id"], worker["code_version"], worker["hosts"], worker["gone"], worker["isolation"]) == (
        str(worker_id),
        "0.0.0",
        [{"package": "orders", "version": "1.0"}],
        False,
        "development",
    )


def test_the_list_of_workers_is_a_table_for_people(database: str, fcon: Fcon):
    worker_id = start_worker(store_on(database), DEFAULT, "0.0.0", (Hosted("orders", "1.0"),))

    code, output = fcon("workers")

    [heading, row, _, _] = output.splitlines()
    assert code == 0
    assert heading.split() == ["WORKER", "CODE", "HOSTS", "ISOLATION", "LAST", "HEARD", "FROM", "STATE"]
    assert row.split()[:5] == [str(worker_id), "0.0.0", "orders", "1.0", "development"]
    assert row.split()[-1] == "running"


def queue_read(database_url: str, version: str) -> None:
    """A run of a flow of the package orders at `version`, with a read task queued on that version."""
    with store_on(database_url).transaction(DEFAULT) as tx:
        recorded_version = tx.insert(PACKAGE_VERSION, {"package": "orders", "version": version, "checksum": "0" * 64})
        entry = {"kind": "flow", "name": "orders.orders-copy", "package": "orders", "is_in_code": True}
        flow = tx.insert(CATALOG_ENTRY, {**entry, "package_version_id": recorded_version["id"]})
        flow_id = UUID(str(flow["id"]))
        partition = tx.insert(PARTITION, {"dataset_id": new_id(), "values": Jsonb({}), "values_key": "{}"})
        run_id = add_run(tx, NewRun(flow_id=flow_id, started_by="backfill"))
        add_task(tx, NewTask("read", flow_id, version, run_id=run_id, partition_id=UUID(str(partition["id"]))))


def test_the_list_names_the_versions_waiting_work_needs_and_no_worker_hosts(database: str, fcon: Fcon):
    queue_read(database, "1.0")

    code, output = fcon("workers")

    assert (code, output.splitlines()[-1]) == (0, "no worker hosts orders 1.0, which waiting work needs.")


def test_the_list_counts_the_waiting_work_by_kind(database: str, fcon: Fcon):
    queue_read(database, "1.0")

    code, output = fcon("workers")

    assert (code, output.splitlines()[1]) == (0, "waiting: 0 plan, 1 read, 0 seal, 0 deliver")


def test_the_list_as_json_counts_the_waiting_work_by_kind(database: str, fcon: Fcon):
    queue_read(database, "1.0")

    code, output = fcon("workers", "--json")

    assert (code, json.loads(output)["waiting"]) == (0, {"plan": 0, "read": 1, "seal": 0, "deliver": 0})


def test_the_list_says_when_there_are_no_workers(database: str, fcon: Fcon):
    assert fcon("workers") == (
        0,
        "no worker is running.\nwaiting: 0 plan, 0 read, 0 seal, 0 deliver\nno server schedules.\n",
    )


@pytest.fixture
def leading(database: str) -> Iterator[Leadership]:
    """The server host-a:1 scheduling on the test's database, since noon on 8 December 2026, until the test ends."""
    free_the_scheduler(database)
    leadership = Leadership(database, "host-a:1", FixedClock(datetime(2026, 12, 8, 12, tzinfo=UTC)))
    leadership.hold()
    yield leadership
    leadership.step_down()


@pytest.mark.usefixtures("leading")
def test_the_list_names_the_server_scheduling_and_since_when(fcon: Fcon):
    code, output = fcon("workers")

    assert (code, output.splitlines()[2]) == (0, "scheduling: host-a:1 since 2026-12-08T12:00:00+00:00")


@pytest.mark.usefixtures("leading")
def test_the_list_as_json_names_the_server_scheduling_with_its_term(fcon: Fcon):
    code, output = fcon("workers", "--json")

    assert (code, json.loads(output)["scheduler"]) == (
        0,
        {"server": "host-a:1", "since": "2026-12-08T12:00:00+00:00", "term": 1},
    )


def test_the_list_as_json_says_no_server_schedules(database: str, fcon: Fcon):
    assert json.loads(fcon("workers", "--json")[1])["scheduler"] is None


def test_a_worker_for_code_other_than_the_recorded_versions_does_not_start(database: str, fcon: Fcon, tmp_path: Path):
    recorded(database, "0" * 64)

    code, output = fcon("worker", "--package", str(package_folder(tmp_path)))

    assert code == 2
    assert "error: the code of orders differs from version 1.0 in the catalog." in output
    assert "Record it first" in output
    assert fcon("workers")[1].startswith("no worker is running.\n")


def stop_signal(process: subprocess.Popen[bytes]) -> None:
    """Asks the process to stop as a container or a person at a terminal does."""
    if sys.platform == "win32":
        process.send_signal(signal.CTRL_BREAK_EVENT)
    else:
        process.send_signal(signal.SIGTERM)


def test_a_worker_runs_listed_until_a_stop_signal_then_ends_well(database: str, tmp_path: Path):
    folder = package_folder(tmp_path)
    recorded(database, code_checksum(folder / "src", "orders", package="orders", version="1.0"))
    store, viewer = store_on(database), Caller(DEFAULT, Role.VIEWER)
    process = subprocess.Popen(
        [sys.executable, "-m", "fcon_cli", "worker", "--package", str(folder)],
        cwd=tmp_path,
        env={**os.environ, "FCON_DATABASE_URL": database},
        stdin=subprocess.DEVNULL,
        # Its own process group, so the stop signal reaches it alone.
        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        start_new_session=sys.platform != "win32",
    )
    deadline = time.monotonic() + WITHIN_S
    while not list_workers(store, viewer).workers and process.poll() is None and time.monotonic() < deadline:
        time.sleep(0.2)
    assert [each.hosts for each in list_workers(store, viewer).workers] == [(Hosted("orders", "1.0"),)]

    stop_signal(process)

    assert process.wait(timeout=WITHIN_S) == 0
    assert list_workers(store, viewer).workers == ()


def test_a_worker_logs_what_it_does_one_json_object_a_line(database: str, fcon: Fcon, monkeypatch: pytest.MonkeyPatch):
    """An operator reads from the log how each task ended: with logging not set up, only warnings came out."""

    def one_task(*_arguments: object) -> None:
        logging.getLogger("fcon.hosting").info("read task 1 ended crashed (out_of_memory)")

    monkeypatch.setattr(worker_command, "run", one_task)

    code, output = fcon("worker")

    assert (code, json.loads(output)["message"]) == (0, "read task 1 ended crashed (out_of_memory)")


def test_a_worker_for_code_that_cannot_be_imported_does_not_start(database: str, fcon: Fcon, tmp_path: Path):
    folder = package_folder(tmp_path)
    (folder / "src" / "orders" / "datasets.py").write_text("import no_such_library", encoding="utf-8")
    recorded(database, "0" * 64)

    code, output = fcon("worker", "--package", str(folder))

    assert code == 2
    assert "error: the code of orders 1.0 cannot be read: " in output
    assert "no_such_library" in output


def test_a_worker_with_tasks_at_once_that_are_not_a_number_does_not_start(
    database: str, fcon: Fcon, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("FCON_WORKER_TASKS", "many")

    code, output = fcon("worker", "--package", str(package_folder(tmp_path)))

    assert code == 2
    assert output.startswith("error: FCON_WORKER_TASKS is not a number of tasks: many.")


def test_a_workers_folders_are_read_as_its_hosts_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """A production worker, which runs as root, reads a folder's code as a pool user, never as itself."""
    isolated = HostSetup(mode="isolated")
    seen: list[HostSetup] = []

    def prepared(settings: WorkerSettings) -> WorkerSettings:
        return replace(settings, hosts=isolated)

    def checked_code(_store: object, _context: object, _folder: Path, setup: HostSetup) -> None:
        seen.append(setup)

    def nothing(*_: object) -> None:
        return None

    monkeypatch.setattr(worker_command, "prepared", prepared)
    monkeypatch.setattr(worker_command, "open_store", nothing)
    monkeypatch.setattr(worker_command, "run_worker", nothing)
    monkeypatch.setattr(worker_command, "checked_code", checked_code)

    worker_command.run(
        DatabaseSettings("postgresql://unused", "postgresql://unused"), [tmp_path], threading.Event(), WorkerSettings()
    )

    assert seen == [isolated]
