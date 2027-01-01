"""A read or deliver task's host gets its connector's connection values (connection-secrets decision 7).

The package's dataset `prices` reads through the connection `erp-prices`, its dataset `stock`
through `erp-stock`, and the route `warehouse` writes through `erp-prices` too. Each connector
notes what its settings gave it: the base address, whether the key was the accepted one, and the
host's environment's names. The worker hands each task only its connector's connection's values,
the secrets opened with the worker's key; without the key a secret is left out with a warning,
and the host ends the task saying the secret has no value. The dataset `sales` is read from a
table of stores (#94), each row's source through its store's own connection, `store-01` and
`store-02`: a slice's read gets its row's connection's values.
"""

import json
import logging
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from connections_kit import KEY_TEXT, REASON

from fcon_server.connections.changing import Target, set_secret, set_setting
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.data.blocks import decode_records
from fcon_server.data.partitions import ensure_partition, parse_scheme
from fcon_server.data.reading import start_read
from fcon_server.data.versions import Dataset
from fcon_server.engine.claims import ClaimedTask, claim
from fcon_server.engine.runs import NewRun, add_run, start_run
from fcon_server.engine.settings import default_settings
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role
from fcon_server.worker.deliveries import run_deliver
from fcon_server.worker.hosts import Host, HostedCode, start_host
from fcon_server.worker.reads import RunningTask, run_read
from fcon_server.worker.supervisor import WorkerSettings, run_worker

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

CACHE = Path(tempfile.mkdtemp(prefix="fcon-test-environments-"))  # never the user's own cache, which a worker cleans
KEY = EncryptionKey(KEY_TEXT)
ACCEPTED = "k3y-0f-the-trial"
PRICES_ADDRESS = "https://prices.example.test/api"
STOCK_ADDRESS = "https://stock.example.test/api"

PACKAGE = """
import json, os
from pathlib import Path

import fcon_sdk as fc
from fcon_sdk.testing import MemorySource

FOLDER = Path(%(folder)r)
ACCEPTED = %(accepted)r


class ErpSettings(fc.Settings):
    base_address: str = "https://erp.example.test/api"
    api_key: fc.Secret = fc.Secret("erp-api-key")


class StockSettings(fc.Settings):
    base_address: str = "https://erp.example.test/api"


def _noted(ctx):
    # What the connector's settings gave it, and the names of the host's environment.
    return {
        "base_address": ctx.settings.base_address,
        "key_accepted": getattr(ctx.settings, "api_key", None) is not None and ctx.settings.api_key.reveal() == ACCEPTED,
        "environment": sorted(os.environ),
    }


class Prices(MemorySource):
    connection = "erp-prices"
    settings = ErpSettings

    def read(self, ctx, pos, partition=None):
        self.put({"id": 1, **_noted(ctx)})
        yield from super().read(ctx, pos, partition)


class Stock(MemorySource):
    connection = "erp-stock"
    settings = StockSettings

    def read(self, ctx, pos, partition=None):
        self.put({"id": 1, **_noted(ctx)})
        yield from super().read(ctx, pos, partition)


class Warehouse(fc.Destination):
    write_mode = "upsert"
    repeat_safe = "update_by_key"
    connection = "erp-prices"
    settings = ErpSettings

    def write(self, ctx, block):
        (FOLDER / "noted.json").write_text(json.dumps(_noted(ctx)), encoding="utf-8")
        return fc.Outcomes.all_applied(block)


prices = fc.Dataset("prices", source=Prices([], key="id"), key="id", change=fc.Full())
prices_flow = fc.Flow("prices-copy", prices, to=[Warehouse("warehouse")])
stock = fc.Dataset("stock", source=Stock([], key="id"), key="id", change=fc.Full())
stock_flow = fc.Flow("stock-copy", stock, to=[Warehouse("stock-warehouse")])


class StoreSystem(MemorySource):
    settings = StockSettings

    def read(self, ctx, pos, partition=None):
        self.put({"id": 1, **_noted(ctx)})
        yield from super().read(ctx, pos, partition)


def store_system(connection):
    source = StoreSystem([], key="id")
    source.connection = connection
    return source


stores = fc.Slices(
    "store",
    [fc.Slice("store-01", source=store_system("store-01")), fc.Slice("store-02", source=store_system("store-02"))],
)
sales = fc.Dataset("sales", source=stores, key="id", change=fc.Full())
sales_flow = fc.Flow("sales-copy", sales, to=[Warehouse("sales-warehouse")])
"""


@dataclass(frozen=True)
class Id:
    id: UUID


@dataclass(frozen=True)
class Data:
    data: bytes


@dataclass(frozen=True)
class State:
    state: str


@dataclass(frozen=True)
class Attempt:
    outcome: str
    error_message: str | None


_ENTRY = "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND name = %(name)s"
_OPEN_RECORDS = """
    SELECT block.data FROM fcon.record_block AS block
    JOIN fcon.version AS version ON version.tenant_id = block.tenant_id AND version.id = block.version_id
    WHERE block.tenant_id = %(tenant_id)s AND version.tenant_id = %(tenant_id)s AND version.dataset_id = %(dataset_id)s
        AND version.state = 'open' AND block.kind = 'records'
"""
_STATE = "SELECT state FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s"
_ATTEMPTS = "SELECT outcome, error_message FROM fcon.task_attempt WHERE tenant_id = %(tenant_id)s AND task_id = %(id)s"


@dataclass
class Erp:
    """The test's package, recorded, and what the tests do with its connections and tasks."""

    store: Store
    tenant: Context
    code: HostedCode
    folder: Path

    @property
    def package(self) -> str:
        return self.code.hosted.package

    def entry(self, name: str) -> UUID:
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_one(Id, _ENTRY, {"name": f"{self.package}.{name}"})
        assert found is not None
        return found.id

    def operator(self) -> Caller:
        return Caller(replace(self.tenant, reason=REASON), Role.OPERATOR)

    def set(self, connection: str, setting: str, value: str) -> None:
        set_setting(self.store, self.operator(), Target(connection, setting), value)

    def set_secret(self, connection: str, secret: str, value: str) -> None:
        set_secret(self.store, self.operator(), Target(connection, secret), value, key=KEY)

    def queued_read(self, dataset: str, store: str | None = None) -> UUID:
        """A started run of the dataset's flow with a read queued, of the whole dataset or a store's slice: its id."""
        scheme, values = ("", {}) if store is None else ("store", {"store": store})
        with self.store.transaction(self.tenant) as tx:
            partition = ensure_partition(tx, self.entry(dataset), parse_scheme(scheme), values)
            run_id = add_run(tx, NewRun(flow_id=self.entry(f"{dataset}-copy"), started_by="backfill"))
            assert run_id is not None
            start_run(tx, run_id)
            task_id = add_task(
                tx, NewTask("read", self.entry(f"{dataset}-copy"), "1.0", run_id=run_id, partition_id=partition.id)
            )
        assert task_id is not None
        return task_id

    def claimed_read(self, dataset: str, store: str | None = None) -> ClaimedTask:
        self.queued_read(dataset, store)
        with self.store.transaction(self.tenant) as tx:
            claimed = claim(tx, default_settings())
        assert claimed is not None
        return claimed

    def read_noted(self, dataset: str) -> dict[str, Any]:
        """What the dataset's source noted in the one record its read wrote."""
        with self.store.transaction(self.tenant) as tx:
            blocks = tx.fetch_all(Data, _OPEN_RECORDS, {"dataset_id": self.entry(dataset)})
        (record,) = [record.fields for block in blocks for record in decode_records(block.data)]
        return dict(record)

    def claimed_delivery(self) -> ClaimedTask:
        read = start_read(self.store, self.tenant, Dataset(self.entry("prices"), "id"))
        read.add([{"id": 1}])
        read.seal()
        with self.store.transaction(self.tenant) as tx:
            found = claim(tx, default_settings(), hosted=[(self.package, "1.0")], kinds=["deliver"])
        assert found is not None
        return found

    def delivered_noted(self) -> dict[str, Any]:
        return json.loads((self.folder / "noted.json").read_text(encoding="utf-8"))

    def state(self, task_id: UUID) -> str:
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_one(State, _STATE, {"id": task_id})
        assert found is not None
        return found.state

    def attempts(self, task_id: UUID) -> list[Attempt]:
        with self.store.transaction(self.tenant) as tx:
            return tx.fetch_all(Attempt, _ATTEMPTS, {"id": task_id})


@pytest.fixture
def erp(store: Store, tenant: Context, record_package: Callable[[str], HostedCode], tmp_path: Path) -> Erp:
    folder = tmp_path / "erp"
    folder.mkdir()
    return Erp(store, tenant, record_package(PACKAGE % {"folder": str(folder), "accepted": ACCEPTED}), folder)


@pytest.fixture
def host(erp: Erp) -> Iterator[Host]:
    started = start_host(erp.code)
    yield started
    started.close()


def read(erp: Erp, host: Host, dataset: str, key: EncryptionKey | None = KEY, store: str | None = None) -> ClaimedTask:
    claimed = erp.claimed_read(dataset, store)
    run_read(erp.store, erp.tenant, RunningTask(claimed, default_settings(), key=key), host, erp.code)
    return claimed


def test_a_read_gets_its_connections_values_and_secret(erp: Erp, host: Host):
    erp.set("erp-prices", "base_address", PRICES_ADDRESS)
    erp.set_secret("erp-prices", "erp-api-key", ACCEPTED)

    read(erp, host, "prices")

    noted = erp.read_noted("prices")
    assert (noted["base_address"], noted["key_accepted"]) == (PRICES_ADDRESS, True)


def test_a_read_gets_only_its_own_connections_values(erp: Erp, host: Host):
    erp.set("erp-prices", "base_address", PRICES_ADDRESS)
    erp.set("erp-stock", "base_address", STOCK_ADDRESS)

    read(erp, host, "stock")

    assert erp.read_noted("stock")["base_address"] == STOCK_ADDRESS


def test_a_stores_slice_is_read_with_its_rows_connections_values(erp: Erp, host: Host):
    erp.set("store-01", "base_address", PRICES_ADDRESS)
    erp.set("store-02", "base_address", STOCK_ADDRESS)

    read(erp, host, "sales", store="store-02")

    assert erp.read_noted("sales")["base_address"] == STOCK_ADDRESS


def test_a_delivery_gets_its_destinations_connections_values_and_secret(erp: Erp, host: Host):
    erp.set("erp-prices", "base_address", PRICES_ADDRESS)
    erp.set_secret("erp-prices", "erp-api-key", ACCEPTED)
    claimed = erp.claimed_delivery()

    run_deliver(erp.store, erp.tenant, RunningTask(claimed, default_settings(), key=KEY), host, erp.code)

    noted = erp.delivered_noted()
    assert (noted["base_address"], noted["key_accepted"]) == (PRICES_ADDRESS, True)


def test_without_the_key_the_secret_is_left_out_and_the_read_fails_saying_it_has_no_value(
    erp: Erp, host: Host, caplog: pytest.LogCaptureFixture
):
    erp.set_secret("erp-prices", "erp-api-key", ACCEPTED)
    caplog.set_level(logging.WARNING, logger="fcon.worker")

    claimed = read(erp, host, "prices", key=None)

    (attempt,) = erp.attempts(claimed.id)
    assert attempt.outcome == "failed"
    assert "the secret erp-api-key" in str(attempt.error_message)
    assert "the secret erp-api-key of erp-prices is left out: the worker has no FCON_ENCRYPTION_KEY" in caplog.text


def test_the_host_has_no_database_address_or_key_in_its_environment(
    erp: Erp, monkeypatch: pytest.MonkeyPatch, database_url: str
):
    monkeypatch.setenv("FCON_DATABASE_URL", database_url)
    monkeypatch.setenv("FCON_ENCRYPTION_KEY", KEY_TEXT)
    erp.set_secret("erp-prices", "erp-api-key", ACCEPTED)
    started = start_host(erp.code)
    try:
        read(erp, started, "prices")
    finally:
        started.close()

    assert [name for name in erp.read_noted("prices")["environment"] if name.startswith("FCON_")] == []


def test_a_worker_given_the_key_hands_its_reads_their_secrets(erp: Erp):
    erp.set_secret("erp-prices", "erp-api-key", ACCEPTED)
    task_id = erp.queued_read("prices")
    stop = threading.Event()
    worker = threading.Thread(
        target=run_worker,
        args=(
            erp.store,
            erp.tenant,
            (erp.code,),
            stop,
            WorkerSettings(beat_every_s=0.05, encryption_key=KEY, cache=CACHE),
        ),
    )
    worker.start()
    try:
        deadline = time.monotonic() + 20
        while erp.state(task_id) not in ("done", "failed") and time.monotonic() < deadline:
            time.sleep(0.05)
    finally:
        stop.set()
        worker.join(20)

    assert erp.read_noted("prices")["key_accepted"] is True
