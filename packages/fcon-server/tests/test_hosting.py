"""One read task through a package host, from the supervisor's side (host-boundary tasks 3.1 to 3.3 and 5).

Most tests start a real host process on a package module written for the test, and write into
open versions in a real Postgres, fenced by a claimed task's lease. A host that breaks the rules
(skipping its own checks, forging frames) is a scripted stand-in, since the real host keeps them.
"""

import io
import logging
import os
import subprocess
import sys
import textwrap
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import cast
from uuid import UUID

import pytest
from server_kit import ScriptedHost, a_delivery

from fcon_sdk.boundary.blocks import CrossingRecord, encode_block
from fcon_sdk.boundary.event_reads import EventRecord, events_of
from fcon_sdk.core.partitions import Field, Scheme
from fcon_sdk.core.shape import read_shape
from fcon_sdk.values import Partition
from fcon_server.data.blocks import decode_records
from fcon_server.data.lookups import LookupFailedError
from fcon_server.data.missing import missing_keys
from fcon_server.data.reading import Read, ReadSettings, start_read
from fcon_server.data.versions import Dataset
from fcon_server.engine.claims import ClaimedTask, claim
from fcon_server.engine.settings import default_settings
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.hosting import process, session
from fcon_server.hosting.process import (
    Crash,
    HostProcess,
    HostSetup,
    Place,
    StopReason,
    crash_of,
    host_environment,
    start_host,
)
from fcon_server.hosting.session import DatasetChecks, FailedFetch, ReadRequest, run_read
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

TOKEN = "tok-3f9a-secret"
ENGINE = default_settings()
CHECKS = DatasetChecks(read_shape({"order_id": int, "amount": int}))
FETCHING = DatasetChecks(read_shape({"order_id": int, "amount": int}), fetches=True)
EARLIER_SDK = (
    "the package was built with an earlier fcon-sdk, which can't say which answer of a record came last, "
    "and its dataset's source fetches: install the package again with a newer fcon-sdk"
)
BY_STORE = Scheme((Field("store", "value", "store"),))

SHOP = """
import fcon_sdk as fc

class ShopSettings(fc.Settings):
    token: fc.Secret = fc.Secret("shop_token")

class Shop(fc.Source):
    settings = ShopSettings

    def read(self, ctx, pos, partition=None):
        print("the package printed", ctx.settings.token.reveal())
        ctx.log.info("reading with %s", ctx.settings.token.reveal())
        yield fc.Block([{"order_id": 1, "amount": 10, "note": "token " + ctx.settings.token.reveal()},
                        {"order_id": 2, "amount": "ten"}], cursor={"page": 1})
        yield fc.Block([{"order_id": 3, "amount": 30}], cursor={"page": 2}, last=True)

orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Full())
"""


def source(body: str) -> str:
    """A package whose source runs `body` (indented as the read's own) and then yields one record."""
    return f"""
import os, time
import fcon_sdk as fc
from datetime import UTC, datetime, timedelta

class Shop(fc.Source):
    def read(self, ctx, pos, partition=None):
{textwrap.indent(textwrap.dedent(body), " " * 8)}
        yield fc.Block([{{"order_id": 1, "amount": 1}}], last=True)

orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Full())
"""


@dataclass
class Package:
    """A package folder for the test, and the module it holds."""

    folder: Path
    module: str = ""

    def write(self, code: str) -> str:
        self.module = f"shop_flows_{uuid.uuid4().hex}"
        (self.folder / f"{self.module}.py").write_text(code, encoding="utf-8")
        return self.module

    def request(self, **changes: object) -> ReadRequest:
        request = ReadRequest("shop-flows", 1, (self.module,), "orders", secrets={"shop_token": TOKEN})
        return replace(request, **changes)  # pyright: ignore[reportArgumentType]  # the test's own changes


@pytest.fixture
def package(tmp_path: Path) -> Package:
    return Package(tmp_path)


@pytest.fixture
def host(package: Package) -> Iterator[HostProcess]:
    running = start_host([str(package.folder)])
    yield running
    running.close()


def claimed_task(store: Store, tenant: Context, flow_id: UUID) -> ClaimedTask:
    with store.transaction(tenant) as tx:
        add_task(tx, NewTask(kind="deliver", flow_id=flow_id, package_version="1.0.0", delivery_id=a_delivery(tx)))
    with store.transaction(tenant) as tx:
        claimed = claim(tx, ENGINE)
    assert claimed is not None
    return claimed


@pytest.fixture
def claimed(store: Store, tenant: Context, flow_id: UUID) -> ClaimedTask:
    return claimed_task(store, tenant, flow_id)


@pytest.fixture
def read(store: Store, tenant: Context) -> Read:
    return start_read(store, tenant, Dataset(id=new_id(), key_field="order_id"))


class NoCustomers:
    """The lookups of a package that has no dataset "customers"."""

    def records(self, dataset: str, keys: Sequence[str]) -> Mapping[str, Mapping[str, object]]:
        raise LookupFailedError(f"no dataset {dataset} to look up")


class Customers:
    """The lookups a test's supervisor serves: one customer."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, list[str]]] = []

    def records(self, dataset: str, keys: Sequence[str]) -> Mapping[str, Mapping[str, object]]:
        self.asked.append((dataset, list(keys)))
        return {"c1": {"id": "c1", "name": "Ada"}} if "c1" in keys else {}


def stored(store: Store, tenant: Context, read: Read) -> list[dict[str, object]]:
    with store.transaction(tenant) as tx:
        rows = tx.fetch_all(
            Data,
            "SELECT b.data FROM fcon.record_block b WHERE b.tenant_id = %(tenant_id)s AND b.kind = 'records'"
            " AND b.version_id IN (SELECT v.id FROM fcon.version v"
            " WHERE v.tenant_id = %(tenant_id)s AND v.read_id = %(read_id)s) ORDER BY b.number",
            {"read_id": read.read_id},
        )
    return [record.fields for row in rows for record in decode_records(row.data)]


def written(store: Store, tenant: Context, read: Read) -> int:
    """How many blocks, of records, keys or deletes, the read has written."""
    with store.transaction(tenant) as tx:
        rows = tx.fetch_all(
            Data,
            "SELECT b.data FROM fcon.record_block b WHERE b.tenant_id = %(tenant_id)s"
            " AND b.version_id IN (SELECT v.id FROM fcon.version v"
            " WHERE v.tenant_id = %(tenant_id)s AND v.read_id = %(read_id)s)",
            {"read_id": read.read_id},
        )
    return len(rows)


@dataclass(frozen=True)
class Data:
    data: bytes


@dataclass(frozen=True)
class Cursor:
    read_cursor: object


def read_cursor(store: Store, tenant: Context, read: Read) -> object:
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(
            Cursor,
            "SELECT read_cursor FROM fcon.version WHERE tenant_id = %(tenant_id)s AND read_id = %(read_id)s",
            {"read_id": read.read_id},
        )
    return None if row is None else row.read_cursor


def test_closing_a_host_that_ignores_its_input_ending_kills_it() -> None:
    stubborn = subprocess.Popen(  # a package that ignores its input ending
        [sys.executable, "-c", "import time; time.sleep(120)"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    host = HostProcess(stubborn, Place(HostSetup()))

    host.close()

    assert stubborn.poll() is not None


class TestARealHost:
    def test_a_read_crosses_block_by_block_into_open_versions(
        self, store: Store, tenant: Context, host: HostProcess, package: Package, claimed: ClaimedTask, read: Read
    ) -> None:
        package.write(SHOP)

        ending = run_read(host, claimed, ENGINE, read, package.request(), CHECKS, Customers())

        assert (ending.outcome, ending.complete, ending.blocks, ending.records) == ("done", True, 2, 2)
        assert [(each.key, each.reason) for each in ending.set_aside] == [("2", "amount is a text, not a whole number")]
        assert [record["order_id"] for record in stored(store, tenant, read)] == [1, 3]
        assert read_cursor(store, tenant, read) == {"page": 2}

    def test_a_secret_never_reaches_a_stored_record_a_log_line_or_the_hosts_output(
        self,
        store: Store,
        tenant: Context,
        host: HostProcess,
        package: Package,
        claimed: ClaimedTask,
        read: Read,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        package.write(SHOP)

        with caplog.at_level(logging.INFO, logger="fcon.hosting"):
            run_read(host, claimed, ENGINE, read, package.request(), CHECKS, Customers())
            host.close()

        assert stored(store, tenant, read)[0]["note"] == "token ****"
        assert "reading with ****" in caplog.text
        assert "the package printed ****" in caplog.text
        assert TOKEN not in caplog.text

    def test_a_secret_used_as_a_field_name_is_stored_masked(
        self, store: Store, tenant: Context, host: HostProcess, package: Package, claimed: ClaimedTask, read: Read
    ) -> None:
        package.write(
            source(
                'yield fc.Block([{"order_id": 2, "amount": 1, os.environ.get("X", "") + ctx.settings.token.reveal(): 1}])'
            ).replace(
                "class Shop(fc.Source):",
                "class S(fc.Settings):\n    token: fc.Secret = fc.Secret('shop_token')\n\nclass Shop(fc.Source):\n    settings = S",
            )
        )

        run_read(host, claimed, ENGINE, read, package.request(), DatasetChecks(), Customers())

        assert "****" in stored(store, tenant, read)[0]
        assert TOKEN not in str(stored(store, tenant, read))

    def test_the_host_finds_no_server_variable_and_no_database_address(
        self, host: HostProcess, package: Package, claimed: ClaimedTask, read: Read, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        package.write(source('raise fc.Fail(" ".join(sorted(os.environ)))'))

        ending = run_read(host, claimed, ENGINE, read, package.request(), DatasetChecks(), Customers())

        assert ending.outcome == "lasting"
        assert "PYTHONPATH" in str(ending.reason)
        assert "FCON_" not in str(ending.reason)

    def test_only_allowlisted_variables_and_the_packages_path_are_kept(self) -> None:
        parent = {"Path": "/bin", "FCON_DATABASE_URL": "postgresql://x", "AWS_SECRET": "s", "COVERAGE_RUN": "1"}

        assert host_environment(parent, ["/pkg", "/lib"]) == {
            "Path": "/bin",
            "COVERAGE_RUN": "1",
            "PYTHONPATH": os.pathsep.join(["/pkg", "/lib"]),
            "FCON_WORKER_PID": str(os.getpid()),  # the host takes it out before any package code runs
        }

    def test_the_host_does_not_start_in_the_workers_folder(
        self, host: HostProcess, package: Package, claimed: ClaimedTask, read: Read
    ) -> None:
        package.write(source("raise fc.Fail(os.getcwd())"))

        ending = run_read(host, claimed, ENGINE, read, package.request(), DatasetChecks(), Customers())

        assert ending.reason not in (os.getcwd(), str(package.folder))

    def test_a_host_writing_without_end_has_its_lines_dropped_past_the_cap(
        self,
        package: Package,
        claimed: ClaimedTask,
        read: Read,
        caplog: pytest.LogCaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(process, "LOGGED_LINES", 3)
        package.write(source('[print("noise", n, file=__import__("sys").stderr, flush=True) for n in range(10)]'))
        host = start_host([str(package.folder)])

        with caplog.at_level(logging.INFO, logger="fcon.hosting"):
            run_read(host, claimed, ENGINE, read, package.request(), DatasetChecks(), Customers())
            host.close()

        assert len([each for each in caplog.records if "said: noise" in each.getMessage()]) == 3
        assert caplog.text.count("the rest are dropped") == 1

    def test_a_long_line_of_output_is_masked_before_it_is_cut(
        self, host: HostProcess, package: Package, claimed: ClaimedTask, read: Read, caplog: pytest.LogCaptureFixture
    ) -> None:
        package.write(source(f'print("x" * 4090 + "{TOKEN}" + "y" * 100_000)'))

        with caplog.at_level(logging.INFO, logger="fcon.hosting"):
            run_read(host, claimed, ENGINE, read, package.request(), DatasetChecks(), Customers())
            host.close()

        (said,) = [record.getMessage() for record in caplog.records if "said:" in record.getMessage()]
        assert TOKEN[:6] not in said
        assert len(said) < 4_200

    def test_a_slice_read_hands_the_host_its_partition(
        self, store: Store, tenant: Context, host: HostProcess, package: Package, claimed: ClaimedTask, read: Read
    ) -> None:
        package.write(source('yield fc.Block([{"order_id": 9, "amount": 1, "day": partition.values["day"]}])'))
        day = Partition({"day": "2026-10-18"}, datetime(2026, 10, 18, tzinfo=UTC), datetime(2026, 10, 19, tzinfo=UTC))

        run_read(host, claimed, ENGINE, read, package.request(partition=day), DatasetChecks(), Customers())

        assert stored(store, tenant, read)[0]["day"] == "2026-10-18"

    def test_a_retry_ends_passing_with_its_wait(
        self, host: HostProcess, package: Package, claimed: ClaimedTask, read: Read
    ) -> None:
        package.write(source('raise fc.Retry(timedelta(seconds=90), "busy")'))

        ending = run_read(host, claimed, ENGINE, read, package.request(), DatasetChecks(), Customers())

        assert (ending.outcome, ending.reason, ending.retry_after) == ("passing", "busy", timedelta(seconds=90))

    def test_lookups_are_answered_by_the_supervisor(
        self, store: Store, tenant: Context, host: HostProcess, package: Package, claimed: ClaimedTask, read: Read
    ) -> None:
        package.write(
            SHOP
            + textwrap.dedent("""
                @orders.transform
                def add_name(change, ctx):
                    customer = ctx.lookup("customers").get("c1")
                    return fc.SourceChange(change.key, {**change.record, "customer": customer["name"]})
            """)
        )
        customers = Customers()

        run_read(host, claimed, ENGINE, read, package.request(), CHECKS, customers)

        assert customers.asked == [("customers", ["c1"]), ("customers", ["c1"])]  # once per block
        assert {record["customer"] for record in stored(store, tenant, read)} == {"Ada"}

    def test_a_cancel_asked_for_stops_the_read_at_the_next_block(
        self,
        store: Store,
        tenant: Context,
        host: HostProcess,
        package: Package,
        claimed: ClaimedTask,
        read: Read,
        force_task: Callable[..., None],
    ) -> None:
        package.write(SHOP)
        force_task(tenant, claimed.id, is_cancel_requested=True)

        ending = run_read(host, claimed, ENGINE, read, package.request(), CHECKS, Customers())

        assert (ending.outcome, ending.blocks) == ("cancelled", 1)

    def test_a_lost_lease_writes_nothing_and_stops_the_task_not_the_host(
        self, store: Store, tenant: Context, host: HostProcess, package: Package, claimed: ClaimedTask, read: Read
    ) -> None:
        package.write(SHOP)
        stale = replace(claimed, claim_token=new_id())

        ending = run_read(host, stale, ENGINE, read, package.request(), CHECKS, Customers())

        assert (ending.outcome, ending.blocks) == ("lease_lost", 0)
        assert stored(store, tenant, read) == []
        again = run_read(host, claimed, ENGINE, read, package.request(), CHECKS, Customers())
        assert again.outcome == "done"

    def test_running_out_of_memory_is_a_crash_the_task_caused(
        self, host: HostProcess, package: Package, claimed: ClaimedTask, read: Read
    ) -> None:
        package.write(source("raise MemoryError()"))

        ending = run_read(host, claimed, ENGINE, read, package.request(), DatasetChecks(), Customers())

        assert ending.outcome == "crashed"
        assert ending.crash == Crash("out_of_memory", caused_by_task=True, exit_status=3)

    def test_a_host_that_dies_mid_task_is_a_crash_the_task_caused(
        self, host: HostProcess, package: Package, claimed: ClaimedTask, read: Read
    ) -> None:
        package.write(source("os._exit(5)"))

        ending = run_read(host, claimed, ENGINE, read, package.request(), DatasetChecks(), Customers())

        assert (ending.outcome, ending.crash) == ("crashed", Crash("exited", caused_by_task=True, exit_status=5))

    def test_a_host_stopped_for_its_time_limit_is_a_crash_the_task_caused(
        self, host: HostProcess, package: Package, claimed: ClaimedTask, read: Read
    ) -> None:
        package.write(source("time.sleep(60)"))
        timer = threading.Timer(1.0, host.stop, args=("time_limit",))
        timer.start()

        ending = run_read(host, claimed, ENGINE, read, package.request(), DatasetChecks(), Customers())

        assert ending.outcome == "crashed"
        assert ending.crash is not None
        assert (ending.crash.kind, ending.crash.caused_by_task) == ("time_limit", True)

    def test_the_session_logs_one_line_when_it_ends_without_the_claims_token(
        self, host: HostProcess, package: Package, claimed: ClaimedTask, read: Read, caplog: pytest.LogCaptureFixture
    ) -> None:
        package.write(SHOP)

        with caplog.at_level(logging.INFO, logger="fcon.hosting"):
            run_read(host, claimed, ENGINE, read, package.request(), CHECKS, Customers())

        assert f"read task {claimed.id} of tenant {claimed.tenant_id}, dataset orders, ended done" in caplog.text
        assert "2 blocks, 2 records, 1 set aside, 0 calls" in caplog.text
        assert str(claimed.claim_token) not in caplog.text


def test_closing_a_host_whose_child_holds_its_output_does_not_wait_for_the_child(
    package: Package, claimed: ClaimedTask, read: Read, monkeypatch: pytest.MonkeyPatch
) -> None:
    package.write(
        source('import subprocess, sys\nsubprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])')
    )
    running = start_host([str(package.folder)])
    ending = run_read(
        running, claimed, ENGINE, read, package.request(), DatasetChecks(), Customers()
    )  # starts the child
    monkeypatch.setattr("fcon_server.hosting.process.OUTPUT_WAIT_S", 1.0)
    started = time.monotonic()

    running.close()

    assert ending.outcome == "done"
    assert time.monotonic() - started < 10


def test_closing_a_host_whose_input_cannot_be_closed_still_ends_it(package: Package) -> None:
    running = start_host([str(package.folder)])
    real_input = running.outgoing
    running.outgoing = _Unclosable()
    running.stop("worker_stopping")

    running.close()

    assert running.ended().kind == "stopped"
    real_input.close()


class _Unclosable(io.BytesIO):
    """An input whose first closing fails, as a pipe does on Windows with a frame left in it."""

    failed = False

    def close(self) -> None:
        if not self.failed:
            self.failed = True
            raise OSError(22, "Invalid argument")
        super().close()


class TestCrashKinds:
    @pytest.mark.parametrize(
        ("status", "stopped_for", "crash"),
        [
            (-9, "lease_lost", Crash("stopped", caused_by_task=False, exit_status=-9)),
            (1, "worker_stopping", Crash("stopped", caused_by_task=False, exit_status=1)),
            (-9, "time_limit", Crash("time_limit", caused_by_task=True, exit_status=-9)),
            (3, None, Crash("out_of_memory", caused_by_task=True, exit_status=3)),
            (-11, None, Crash("signal", caused_by_task=True, exit_status=-11)),
            (1, None, Crash("exited", caused_by_task=True, exit_status=1)),
        ],
    )
    def test_how_a_host_ended_says_whether_its_task_caused_it(
        self, status: int, stopped_for: StopReason | None, crash: Crash
    ) -> None:
        assert crash_of(status, stopped_for) == crash


def test_a_host_that_stops_talking_but_runs_on_is_killed_when_its_end_is_awaited() -> None:
    pipe = subprocess.PIPE
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"], stdin=pipe, stdout=pipe, stderr=pipe
    )
    host = HostProcess(process, Place(HostSetup()))

    crash = host.ended(timeout_s=0.5)
    host.close()

    assert crash.caused_by_task


def block(*records: CrossingRecord, **header: object) -> tuple[dict[str, object], bytes]:
    fields: dict[str, object] = {"type": "block", "cursor": 1, "deletes": 0, "last": True, "read": len(records)}
    return fields | {"calls": 2} | header, encode_block(records)


END: tuple[dict[str, object], bytes] = ({"type": "end", "outcome": "done", "complete": True, "calls": 1}, b"")


class TestAHostThatBreaksTheRules:
    def test_records_that_skipped_the_hosts_checks_are_set_aside_by_the_supervisors(
        self, store: Store, tenant: Context, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        host = ScriptedHost(
            block(
                CrossingRecord("1", {"order_id": 1, "amount": 10}),
                CrossingRecord("2", {"order_id": 99, "amount": 20}),
                CrossingRecord("3", {"order_id": 3, "amount": "thirty"}),
                CrossingRecord("4", {"amount": 40}),
                CrossingRecord("", {"amount": 50}, "the record has no order_id, the dataset's key"),
            ),
            END,
        )

        ending = run_read(host, claimed, ENGINE, read, package.request(), CHECKS, Customers())

        assert (ending.outcome, ending.records, ending.calls) == ("done", 1, 3)
        assert [(each.key, each.reason) for each in ending.set_aside] == [
            ("99", "a dataset transform changed the key from 2 to 99"),
            ("3", "amount is a text, not a whole number"),
            ("4", "a record has no order_id, the dataset's key"),
            ("(no key)", "the record has no order_id, the dataset's key"),
        ]
        assert [record["order_id"] for record in stored(store, tenant, read)] == [1]
        assert [frame.header for frame in host.told()][1:] == [{"type": "ack", "cancel": False}]

    def test_a_misfit_fails_the_read_when_the_dataset_asks_and_the_host_is_told_to_stop(
        self, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        host = ScriptedHost(block(CrossingRecord("3", {"order_id": 3, "amount": "thirty"})))

        ending = run_read(
            host, claimed, ENGINE, read, package.request(), replace(CHECKS, fail_version=True), Customers()
        )

        assert (ending.outcome, ending.reason) == (
            "lasting",
            "the shape check failed the read: record 3: amount is a text, not a whole number",
        )
        assert host.told()[-1].header == {"type": "stop", "reason": ending.reason}

    def test_a_key_another_store_holds_is_set_aside_or_fails_the_read_when_the_dataset_asks(
        self, store: Store, tenant: Context, claimed: ClaimedTask, package: Package
    ) -> None:
        dataset = Dataset(
            id=new_id(), key_field="order_id", scheme=BY_STORE, row_field="store", row_names=("store-01", "store-02")
        )
        first = start_read(store, tenant, dataset, [{"store": "store-01"}])
        first.add_block([{"order_id": 1, "store": "store-01", "amount": 10}])
        first.seal()
        record = CrossingRecord("1", {"order_id": 1, "store": "store-02", "amount": 20})
        second = start_read(store, tenant, dataset)

        set_aside = run_read(
            ScriptedHost(block(record), END), claimed, ENGINE, second, package.request(), CHECKS, Customers()
        )
        second.clean_up()
        failed = run_read(
            ScriptedHost(block(record)),
            claimed,
            ENGINE,
            start_read(store, tenant, dataset),
            package.request(),
            replace(CHECKS, fail_version=True),
            Customers(),
        )

        held = "key 1 is already store-01's; make keys unique per store, e.g. a key field that includes the store"
        assert [(each.key, each.reason) for each in set_aside.set_aside] == [("1", held)]
        assert (failed.outcome, failed.reason) == ("lasting", f"the read failed: record 1: {held}")

    def test_deletes_a_package_only_counts_fail_the_read(
        self, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        ending = run_read(ScriptedHost(block(deletes=1)), claimed, ENGINE, read, package.request(), CHECKS, Customers())

        assert (ending.outcome, ending.reason) == (
            "lasting",
            "the source reported deletes without saying of which records: install the package again with a newer fcon-sdk",
        )

    def test_an_earlier_hosts_block_giving_and_skipping_one_key_fails_the_read_writing_none_of_it(
        self, store: Store, tenant: Context, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        """Review 5, level 1.2: a host before fcon-sdk kept each key's last copy loses which answer came last."""
        host = ScriptedHost(block(CrossingRecord("1", {"order_id": 1, "amount": 10}), skipped=["1"]))

        ending = run_read(host, claimed, ENGINE, read, package.request(), CHECKS, Customers())

        assert (ending.outcome, ending.reason, written(store, tenant, read)) == (
            "lasting",
            (
                "a block both gives and skips 1 of its records, so which came last is lost: "
                "install the package again with a newer fcon-sdk"
            ),
            0,
        )

    @pytest.mark.parametrize(
        ("frame", "asked"),
        [
            (block(CrossingRecord("1", {"order_id": 1, "amount": 10}), answered=["1"]), {"fetch": ("1",)}),
            (block(read=1, answered=["1"], deletes=1, deleted_keys=["1"]), {"fetch": ("1",)}),
            (block(CrossingRecord("1", {"order_id": 1, "amount": 10})), {}),
        ],
        ids=["a fetch's record", "a fetch's delete beside a skipped copy", "a plain read's record"],
    )
    def test_an_earlier_hosts_block_for_a_fetching_dataset_fails_the_read_writing_none_of_it(
        self,
        store: Store,
        tenant: Context,
        claimed: ClaimedTask,
        read: Read,
        package: Package,
        frame: tuple[dict[str, object], bytes],
        asked: dict[str, object],
    ) -> None:
        """The owner, 27-Dec-2026: an earlier fcon-sdk can't say which answer of a key came last, so a fetching dataset refuses it.

        It replaces the case-by-case refusals of review 5, level 1.2, and of its check, level 1.1.
        """
        host = ScriptedHost(frame)

        ending = run_read(host, claimed, ENGINE, read, package.request(**asked), FETCHING, NoCustomers())

        assert (ending.outcome, ending.reason, written(store, tenant, read)) == ("lasting", EARLIER_SDK, 0)

    def test_an_earlier_hosts_block_for_a_dataset_that_does_not_fetch_is_written(
        self, store: Store, tenant: Context, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        host = ScriptedHost(block(CrossingRecord("1", {"order_id": 1, "amount": 10})), END)

        ending = run_read(host, claimed, ENGINE, read, package.request(), CHECKS, Customers())

        assert (ending.outcome, written(store, tenant, read)) == ("done", 1)

    def test_a_block_of_a_host_that_keeps_each_keys_last_answer_is_written_for_a_fetching_dataset(
        self, store: Store, tenant: Context, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        host = ScriptedHost(block(CrossingRecord("1", {"order_id": 1, "amount": 10}), last_answers=True), END)

        ending = run_read(host, claimed, ENGINE, read, package.request(), FETCHING, Customers())

        assert (ending.outcome, written(store, tenant, read)) == ("done", 1)

    def test_deletes_of_a_read_of_one_slice_of_a_dataset_split_in_slices_fail_the_read(
        self, store: Store, tenant: Context, claimed: ClaimedTask, package: Package
    ) -> None:
        read = start_read(store, tenant, Dataset(id=new_id(), key_field="order_id", scheme=BY_STORE))
        host = ScriptedHost(block(deletes=1, deleted_keys=["1"]))
        one_slice = package.request(partition=Partition({"store": 12}))

        ending = run_read(host, claimed, ENGINE, read, one_slice, CHECKS, Customers())

        assert (ending.outcome, ending.reason) == (
            "lasting",
            (
                "the source reported deletes in a dataset split in slices, where one could remove another slice's "
                "record: read the dataset in one slice, or leave the deletes out"
            ),
        )

    def test_set_aside_reasons_and_keys_are_masked_and_logged_once_per_block(
        self, claimed: ClaimedTask, read: Read, package: Package, caplog: pytest.LogCaptureFixture
    ) -> None:
        host = ScriptedHost(
            block(
                CrossingRecord(TOKEN, {"order_id": TOKEN, "amount": 1}, f"a dataset transform failed: {TOKEN}"),
                CrossingRecord("3", {"order_id": 3, "amount": "thirty"}),
            ),
            END,
        )

        with caplog.at_level(logging.INFO, logger="fcon.hosting"):
            ending = run_read(host, claimed, ENGINE, read, package.request(), CHECKS, Customers())

        assert next((each.key, each.reason) for each in ending.set_aside) == (
            "****",
            "a dataset transform failed: ****",
        )
        assert TOKEN not in caplog.text
        assert (
            len([record for record in caplog.records if "aside" in record.getMessage()]) == 2
        )  # the block's, the end's

    def test_calls_that_are_not_a_count_are_not_counted(
        self, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        host = ScriptedHost(block(calls=-5), ({"type": "end", "outcome": "done", "calls": True}, b""))

        ending = run_read(host, claimed, ENGINE, read, package.request(), CHECKS, Customers())

        assert ending.calls == 0

    @pytest.mark.parametrize(
        "frame",
        [
            {"type": TOKEN},
            {"type": "end", "outcome": TOKEN},
            {"type": "end", "outcome": "passing", "retry_after_s": TOKEN},
        ],
    )
    def test_a_reason_built_from_what_the_host_sent_is_masked(
        self, claimed: ClaimedTask, read: Read, package: Package, frame: dict[str, object]
    ) -> None:
        ending = run_read(ScriptedHost((frame, b"")), claimed, ENGINE, read, package.request(), CHECKS, Customers())

        assert ending.outcome == "lasting"
        assert TOKEN not in str(ending.reason)

    def test_a_key_the_store_cannot_keep_is_set_aside_and_a_cursor_it_cannot_keep_fails_the_read(
        self, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        host = ScriptedHost(
            block(CrossingRecord("a\x00b", {"order_id": "a\x00b", "amount": 1}), cursor=None),
            block(CrossingRecord("1", {"order_id": 1, "amount": 1}), cursor="a\x00b"),
        )

        ending = run_read(host, claimed, ENGINE, read, package.request(), DatasetChecks(), Customers())

        assert [(each.key, each.reason) for each in ending.set_aside] == [
            ("ab", "the key holds a NUL character, which the store cannot keep")  # kept without it
        ]
        assert (ending.outcome, ending.reason) == (
            "lasting",
            "the read cursor holds a NUL character, which the store cannot keep",
        )

    def test_a_slice_another_read_holds_ends_the_task_passing_and_stops_its_read(
        self, store: Store, tenant: Context, package: Package, claimed: ClaimedTask
    ) -> None:
        dataset = Dataset(id=new_id(), key_field="order_id")
        start_read(store, tenant, dataset, slices=[{}])  # a complete read holds the dataset's one slice
        host = ScriptedHost(block(CrossingRecord("1", {"order_id": 1, "amount": 1})))

        ending = run_read(
            host, claimed, ENGINE, start_read(store, tenant, dataset), package.request(), CHECKS, Customers()
        )

        assert (ending.outcome, ending.blocks) == ("passing", 0)
        assert str(ending.reason).startswith("another read holds a slice of the dataset")
        assert host.told()[-1].header == {"type": "stop", "reason": ending.reason}

    def test_a_host_gone_with_an_os_error_has_crashed(self, claimed: ClaimedTask, read: Read, package: Package) -> None:
        host = ScriptedHost(block(CrossingRecord("1", {"order_id": 1, "amount": 1})))
        host.outgoing = _Refusing(OSError(22, "Invalid argument"))

        ending = run_read(host, claimed, ENGINE, read, package.request(), CHECKS, Customers())

        assert ending.outcome == "crashed"

    def test_a_log_line_is_masked_again_by_the_supervisor(
        self, claimed: ClaimedTask, read: Read, package: Package, caplog: pytest.LogCaptureFixture
    ) -> None:
        host = ScriptedHost(
            ({"type": "log", "level": "ERROR", "logger": f"x{TOKEN}", "message": f"raw {TOKEN}"}, b""), END
        )

        with caplog.at_level(logging.INFO, logger="fcon.hosting"):
            run_read(host, claimed, ENGINE, read, package.request(), CHECKS, Customers())

        assert "x****: raw ****" in caplog.text
        assert TOKEN not in caplog.text

    def test_a_reason_is_stored_without_nul_characters(
        self, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        host = ScriptedHost(({"type": "end", "outcome": "lasting", "reason": "bad\0input"}, b""))

        ending = run_read(host, claimed, ENGINE, read, package.request(), CHECKS, Customers())

        assert ending.reason == "badinput"

    def test_a_task_logging_without_end_has_its_lines_dropped_past_the_cap(
        self,
        claimed: ClaimedTask,
        read: Read,
        package: Package,
        caplog: pytest.LogCaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(session, "LOGGED_LINES", 2)
        line: tuple[dict[str, object], bytes] = (
            {"type": "log", "level": "WARNING", "logger": "shop", "message": "again"},
            b"",
        )
        host = ScriptedHost(line, line, line, line, END)

        with caplog.at_level(logging.INFO, logger="fcon.hosting"):
            run_read(host, claimed, ENGINE, read, package.request(), CHECKS, Customers())

        assert caplog.text.count("again") == 2
        assert caplog.text.count("the rest are dropped") == 1

    def test_a_read_keeps_its_first_set_aside_records_and_counts_them_all(
        self, claimed: ClaimedTask, read: Read, package: Package, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(session, "KEPT_SET_ASIDE", 1)
        host = ScriptedHost(
            block(*(CrossingRecord(str(n), {"order_id": n, "amount": "none"}) for n in range(3))),
            END,
        )

        ending = run_read(host, claimed, ENGINE, read, package.request(), CHECKS, Customers())

        assert (len(ending.set_aside), ending.set_aside_count) == (1, 3)

    def test_a_lookups_answer_over_the_block_cap_ends_the_task_lasting(
        self, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        host = ScriptedHost(({"type": "lookup", "dataset": "customers", "keys": ["c1"]}, b""))

        ending = run_read(host, claimed, ENGINE, read, package.request(block_cap=100), CHECKS, Customers())

        assert (ending.outcome, ending.reason) == (
            "lasting",
            "the answer to a lookup of customers is over the block cap of 100 bytes",
        )

    def test_a_lookup_that_cannot_be_answered_is_refused_naming_why(
        self, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        host = ScriptedHost(({"type": "lookup", "dataset": "customers", "keys": ["c1"]}, b""), END)

        run_read(host, claimed, ENGINE, read, package.request(), CHECKS, NoCustomers())

        refused = [frame for frame in host.told() if frame.type == "lookup_failed"]
        assert [frame.header.get("reason") for frame in refused] == ["no dataset customers to look up"]

    def test_a_forged_lookup_breaks_the_protocol(self, claimed: ClaimedTask, read: Read, package: Package) -> None:
        host = ScriptedHost(({"type": "lookup", "dataset": "customers", "keys": [1]}, b""))

        ending = run_read(host, claimed, ENGINE, read, package.request(), CHECKS, Customers())

        assert (ending.outcome, host.stopped_for) == ("lasting", "protocol")
        assert ending.reason == (
            "the package host broke the protocol: a lookup must name a dataset and give keys as texts"
        )

    @pytest.mark.parametrize(
        ("frame", "reason"),
        [
            (({"type": "shell"}, b""), "the host sent shell"),
            (({"type": "block", "cursor": 1}, b"not arrow"), "the block is not Arrow IPC"),
            (({"type": "end", "outcome": "won"}, b""), "a task cannot end won"),
            (
                ({"type": "end", "outcome": "passing", "retry_after_s": 1e300}, b""),
                "a wait of 1e+300 seconds is not one a task can ask for",
            ),
            (({"type": "block"}, b"x" * 101), "a frame's body of 101 bytes is over the cap of 100"),
        ],
    )
    def test_a_forged_frame_ends_the_task_lasting_and_stops_the_host(
        self, claimed: ClaimedTask, read: Read, package: Package, frame: tuple[dict[str, object], bytes], reason: str
    ) -> None:
        host = ScriptedHost(frame)

        ending = run_read(host, claimed, ENGINE, read, package.request(block_cap=100), CHECKS, Customers())

        assert (ending.outcome, ending.reason) == ("lasting", f"the package host broke the protocol: {reason}")
        assert host.stopped_for == "protocol"

    def test_a_host_that_sends_nothing_has_crashed(self, claimed: ClaimedTask, read: Read, package: Package) -> None:
        ending = run_read(ScriptedHost(), claimed, ENGINE, read, package.request(), CHECKS, Customers())

        assert (ending.outcome, ending.crash) == ("crashed", Crash("exited", caused_by_task=True, exit_status=1))

    def test_a_host_gone_in_the_middle_of_a_frame_has_crashed(
        self, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        host = ScriptedHost()
        host.incoming = io.BytesIO((256).to_bytes(4, "big") + b"{")  # a header of 256 bytes, cut after one

        ending = run_read(host, claimed, ENGINE, read, package.request(), CHECKS, Customers())

        assert ending.outcome == "crashed"

    def test_a_host_gone_while_the_supervisor_talks_to_it_has_crashed(
        self, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        ending = run_read(ScriptedHost(broken=True), claimed, ENGINE, read, package.request(), CHECKS, Customers())

        assert ending.outcome == "crashed"

    def test_a_host_gone_before_it_is_told_to_stop_is_left(
        self, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        host = ScriptedHost(block(deletes=1))
        host.outgoing = _BrokenAfter(1)

        ending = run_read(host, claimed, ENGINE, read, package.request(), CHECKS, Customers())

        assert ending.outcome == "lasting"


class _Refusing(io.BytesIO):
    """Refuses every write with the error it is given."""

    def __init__(self, error: OSError) -> None:
        super().__init__()
        self.error = error

    def write(self, data: object) -> int:  # pyright: ignore[reportIncompatibleMethodOverride]  # refuses everything
        raise self.error


class _BrokenAfter(io.BytesIO):
    """Takes `frames` writes, then refuses."""

    def __init__(self, frames: int) -> None:
        super().__init__()
        self.left = frames

    def write(self, data: object) -> int:  # pyright: ignore[reportIncompatibleMethodOverride]  # refuses after a few
        if self.left == 0:
            raise BrokenPipeError
        self.left -= 1
        return super().write(data)  # pyright: ignore[reportArgumentType]  # bytes, from write_frame


class TestAnEventSealsRead:
    """An event seal's read (events-and-readiness, decision 4): the events or the keys to fetch, the keys answered."""

    def test_the_read_frame_carries_the_events_in_order(
        self, store: Store, tenant: Context, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        host = ScriptedHost(END)
        events = (EventRecord("1", {"order_id": 1}), EventRecord("2", None))

        run_read(host, claimed, ENGINE, read, package.request(events=events), CHECKS, NoCustomers())

        told = host.told()[0]
        assert events_of(told.header["events"], told.body) == events

    def test_the_events_numbers_go_to_the_host_as_the_exact_decimals_kept(
        self, store: Store, tenant: Context, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        host = ScriptedHost(END)
        record = {"order_id": 1, "total": Decimal("12.10"), "share": Decimal("0.30000000000000004")}

        run_read(
            host, claimed, ENGINE, read, package.request(events=(EventRecord("1", record),)), CHECKS, NoCustomers()
        )

        told = host.told()[0]
        assert events_of(told.header["events"], told.body) == (EventRecord("1", record),)

    def test_the_read_frame_carries_the_keys_to_fetch_and_the_batch_size(
        self, store: Store, tenant: Context, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        host = ScriptedHost(END)

        run_read(
            host, claimed, ENGINE, read, package.request(fetch=("1", "2"), fetch_batch_size=50), CHECKS, NoCustomers()
        )

        told = host.told()[0].header
        assert (told["fetch"], told["fetch_batch_size"]) == (["1", "2"], 50)

    def test_the_keys_each_block_answers_are_the_reads_answered_keys(
        self, store: Store, tenant: Context, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        host = ScriptedHost(block(answered=["1"], last=False), block(answered=["2", "3"]), END)

        ending = run_read(host, claimed, ENGINE, read, package.request(fetch=("1", "2", "3")), CHECKS, NoCustomers())

        assert ending.answered == frozenset({"1", "2", "3"})

    def test_a_key_answered_with_no_record_nor_delete_is_kept_as_read(
        self, store: Store, tenant: Context, claimed: ClaimedTask, package: Package
    ) -> None:
        """A transform skipped it: a host built with an earlier library names it answered, and no more (design decision 3)."""
        dataset = Dataset(id=new_id(), key_field="order_id")
        first = start_read(store, tenant, dataset)
        first.add_block([{"order_id": 1, "amount": 10}])
        first.seal()
        read = start_read(store, tenant, dataset, [{}])
        host = ScriptedHost(block(answered=["1"]), END)

        run_read(host, claimed, ENGINE, read, package.request(fetch=("1",)), CHECKS, NoCustomers())

        with store.transaction(tenant) as tx:
            assert missing_keys(tx, dataset, read.read_id, cast(int, read.asked)) == []

    def test_a_batch_failed_for_good_is_kept_on_the_ending(
        self, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        failed = {"keys": ["1", "2"], "outcome": "lasting", "reason": "the order is archived"}
        host = ScriptedHost(block(failed=failed, last=False), block(answered=["3"]), END)

        ending = run_read(host, claimed, ENGINE, read, package.request(fetch=("1", "2", "3")), CHECKS, NoCustomers())

        assert ending.failed_fetches == (FailedFetch(frozenset({"1", "2"}), True, "the order is archived", None),)

    def test_the_wait_a_batch_failed_for_now_asked_for_is_kept_on_the_ending(
        self, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        failed = {"keys": ["1"], "outcome": "passing", "reason": "busy", "retry_after_s": 7200}
        host = ScriptedHost(block(failed=failed), END)

        ending = run_read(host, claimed, ENGINE, read, package.request(fetch=("1",)), CHECKS, NoCustomers())

        assert ending.failed_fetches == (FailedFetch(frozenset({"1"}), False, "busy", timedelta(hours=2)),)

    @pytest.mark.parametrize(
        "failed",
        ["1", {"keys": "1", "outcome": "passing"}, {"keys": ["1"], "outcome": "done"}],
        ids=["not an object", "keys not a list", "an outcome no batch has"],
    )
    def test_a_failed_batch_spelled_wrong_breaks_the_protocol(
        self, claimed: ClaimedTask, read: Read, package: Package, failed: object
    ) -> None:
        host = ScriptedHost(block(failed=failed), END)

        ending = run_read(host, claimed, ENGINE, read, package.request(fetch=("1",)), CHECKS, NoCustomers())

        assert (ending.outcome, host.stopped_for) == ("lasting", "protocol")

    def test_the_keys_a_block_deletes_are_written_as_deletes(
        self, store: Store, tenant: Context, claimed: ClaimedTask, package: Package
    ) -> None:
        dataset = Dataset(id=new_id(), key_field="order_id")
        first = start_read(store, tenant, dataset)
        first.add_block([{"order_id": 1, "amount": 10}])
        first.seal()
        read = start_read(store, tenant, dataset)
        host = ScriptedHost(block(deleted_keys=["1"], answered=["1"]), END)

        run_read(host, claimed, ENGINE, read, package.request(fetch=("1",)), CHECKS, NoCustomers())

        [result] = read.seal()
        assert result.counts.deleted == 1

    @pytest.mark.parametrize("header", [{"deleted_keys": "1"}, {"answered": [1]}], ids=["deleted", "answered"])
    def test_keys_that_are_not_a_list_of_texts_break_the_protocol(
        self,
        store: Store,
        tenant: Context,
        claimed: ClaimedTask,
        read: Read,
        package: Package,
        header: dict[str, object],
    ) -> None:
        host = ScriptedHost(block(**header), END)

        ending = run_read(host, claimed, ENGINE, read, package.request(fetch=("1",)), CHECKS, NoCustomers())

        assert (ending.outcome, host.stopped_for) == ("lasting", "protocol")

    @pytest.mark.parametrize(
        ("asked", "header"),
        [
            ({}, {"answered": ["1"]}),
            ({"fetch": ("1",)}, {"deleted_keys": ["2"], "answered": ["1"]}),
            ({"events": (EventRecord("1", None),)}, {"answered": ["2"]}),
            ({"fetch": ("1",)}, {"failed": {"keys": ["2"], "outcome": "passing", "reason": "busy"}}),
        ],
        ids=[
            "answers on a read of a position",
            "a delete not asked",
            "an answer not asked",
            "a failed key not asked",
        ],
    )
    def test_keys_the_read_did_not_ask_for_break_the_protocol(
        self,
        claimed: ClaimedTask,
        read: Read,
        package: Package,
        asked: dict[str, object],
        header: dict[str, object],
    ) -> None:
        host = ScriptedHost(block(**header), END)

        ending = run_read(host, claimed, ENGINE, read, package.request(**asked), CHECKS, NoCustomers())

        assert (ending.outcome, host.stopped_for) == ("lasting", "protocol")

    def test_a_record_of_a_key_the_read_did_not_ask_for_breaks_the_protocol(
        self, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        asked, unasked = CrossingRecord("1", {"order_id": 1}), CrossingRecord("2", {"order_id": 2})
        host = ScriptedHost(block(asked, unasked, answered=["1"]), END)

        ending = run_read(host, claimed, ENGINE, read, package.request(fetch=("1",)), CHECKS, NoCustomers())

        assert (ending.outcome, host.stopped_for, ending.records) == ("lasting", "protocol", 0)

    def test_a_record_whose_key_a_transform_changed_is_set_aside_under_the_key_asked_for(
        self, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        host = ScriptedHost(block(CrossingRecord("1", {"order_id": 99, "amount": 10}), answered=["1"]), END)

        ending = run_read(host, claimed, ENGINE, read, package.request(fetch=("1",)), CHECKS, NoCustomers())

        assert [each.key for each in ending.set_aside] == ["1"]


@dataclass(frozen=True)
class _ClosedThrough:
    closed_through: datetime


class TestASourceClosingAPeriod:
    """A block's `closed_through`, and a pushed dataset's listing read (webhooks decisions 7 and 8)."""

    def test_a_block_closed_through_a_time_closes_the_dataset_when_the_read_seals(
        self, store: Store, tenant: Context, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        host = ScriptedHost(block(CrossingRecord("1", {"order_id": 1, "amount": 10}), closed_through=MIDNIGHT), END)
        run_read(host, claimed, ENGINE, read, package.request(), CHECKS, Customers())

        read.seal()

        with store.transaction(tenant) as tx:
            found = tx.fetch_one(
                _ClosedThrough,
                "SELECT closed_through FROM fcon.dataset_closure"
                " WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s",
                {"dataset_id": read.dataset.id},
            )
        assert found == _ClosedThrough(datetime(2026, 10, 19, tzinfo=UTC))

    @pytest.mark.parametrize(
        "closed_through", ["yesterday", "2026-10-19T00:00:00", 5], ids=["not-a-time", "no-offset", "a-number"]
    )
    def test_a_closed_through_that_is_not_a_time_with_its_offset_breaks_the_protocol(
        self, claimed: ClaimedTask, read: Read, package: Package, closed_through: object
    ) -> None:
        host = ScriptedHost(block(closed_through=closed_through), END)

        ending = run_read(host, claimed, ENGINE, read, package.request(), CHECKS, Customers())

        assert (ending.outcome, host.stopped_for) == ("lasting", "protocol")

    def test_a_listing_read_asks_the_host_to_list_all(self, claimed: ClaimedTask, read: Read, package: Package) -> None:
        host = ScriptedHost(END)

        run_read(host, claimed, ENGINE, read, package.request(list_all=True), CHECKS, Customers())

        assert host.told()[0].header["list_all"] is True


MIDNIGHT = "2026-10-19T00:00:00+00:00"


class TestACompleteReadsSetAsideRecords:
    """A record a complete read set aside was still read: its stored record is not deleted (webhooks review 2, A)."""

    def test_a_stored_record_read_again_and_set_aside_is_not_deleted(
        self, store: Store, tenant: Context, claimed: ClaimedTask, package: Package
    ) -> None:
        dataset = Dataset(id=new_id(), key_field="order_id")
        first = start_read(store, tenant, dataset, [{}])
        first.add_block([{"order_id": 1, "amount": 10}, {"order_id": 2, "amount": 20}])
        first.seal()
        read = start_read(store, tenant, dataset, [{}])
        host = ScriptedHost(
            block(
                CrossingRecord("1", {"order_id": 1, "amount": 10}),
                CrossingRecord("2", {"order_id": 2, "amount": "twenty"}),
            ),
            END,
        )

        run_read(host, claimed, ENGINE, read, package.request(), CHECKS, Customers())

        [result] = read.seal()
        assert result.counts.deleted == 0

    def test_a_stored_record_read_again_and_skipped_by_a_transform_is_not_deleted(
        self, store: Store, tenant: Context, claimed: ClaimedTask, package: Package
    ) -> None:
        dataset = Dataset(id=new_id(), key_field="order_id")
        first = start_read(store, tenant, dataset, [{}])
        first.add_block([{"order_id": 1, "amount": 10}, {"order_id": 2, "amount": 20}])
        first.seal()
        read = start_read(store, tenant, dataset, [{}])
        host = ScriptedHost(block(CrossingRecord("1", {"order_id": 1, "amount": 10}), skipped=["2"]), END)

        run_read(host, claimed, ENGINE, read, package.request(), CHECKS, Customers())

        [result] = read.seal()
        assert result.counts.deleted == 0


SIGN_IN = {"scheme": "Shop-oauthtoken", "origin": "https://pos.example.test", "allow_http": False}
REJECTED: tuple[dict[str, object], bytes] = (
    {"type": "end", "outcome": "token_rejected", "reason": "the system turned down the access token"},
    b"",
)


class TestASignedInRead:
    def test_the_read_frame_carries_the_tasks_sign_in(self, claimed: ClaimedTask, read: Read, package: Package) -> None:
        host = ScriptedHost(END)

        run_read(host, claimed, ENGINE, read, package.request(sign_in=SIGN_IN), CHECKS, Customers())

        assert host.told()[0].header["sign_in"] == SIGN_IN

    def test_a_read_frame_without_a_sign_in_carries_none(
        self, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        host = ScriptedHost(END)

        run_read(host, claimed, ENGINE, read, package.request(), CHECKS, Customers())

        assert "sign_in" not in host.told()[0].header

    def test_a_read_that_signs_in_may_end_with_its_token_rejected(
        self, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        host = ScriptedHost(REJECTED)

        ending = run_read(host, claimed, ENGINE, read, package.request(sign_in=SIGN_IN), CHECKS, Customers())

        assert ending.outcome == "token_rejected"

    def test_a_read_that_signs_in_no_way_ending_with_its_token_rejected_breaks_the_protocol(
        self, claimed: ClaimedTask, read: Read, package: Package
    ) -> None:
        host = ScriptedHost(REJECTED)

        ending = run_read(host, claimed, ENGINE, read, package.request(), CHECKS, Customers())

        assert (ending.outcome, ending.reason) == (
            "lasting",
            "the package host broke the protocol: a task cannot end token_rejected",
        )


def an_order(order_id: int, amount: int = 10) -> CrossingRecord:
    return CrossingRecord(str(order_id), {"order_id": order_id, "amount": amount})


@dataclass(frozen=True)
class Kept:
    key: str
    is_present: bool


class TestDeletesAPlainReadReports:
    """A source's own word that a record is gone, on a read from a position (http-connector, design decision 7)."""

    @pytest.fixture
    def orders(self, store: Store, tenant: Context) -> Dataset:
        """A dataset that holds order 1."""
        dataset = Dataset(id=new_id(), key_field="order_id")
        first = start_read(store, tenant, dataset)
        first.add_block([{"order_id": 1, "amount": 10}])
        first.seal()
        return dataset

    @pytest.fixture
    def kept_after(
        self, store: Store, tenant: Context, claimed: ClaimedTask, package: Package, orders: Dataset
    ) -> Callable[..., dict[str, bool]]:
        """Reads these blocks into the orders and seals; gives whether each order known is at the source."""

        def read(
            *frames: tuple[dict[str, object], bytes], seal_every: int = 100, seals: bool = True
        ) -> dict[str, bool]:
            read = start_read(store, tenant, orders, settings=ReadSettings(seal_every=seal_every))
            ending = run_read(
                ScriptedHost(*frames, END), claimed, ENGINE, read, package.request(), DatasetChecks(), Customers()
            )
            assert ending.outcome == "done", ending.reason
            if seals:
                read.seal()
            with store.transaction(tenant) as tx:
                rows = tx.fetch_all(
                    Kept,
                    "SELECT key, is_present FROM fcon.record_state"
                    " WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s",
                    {"dataset_id": orders.id},
                )
            return {row.key: row.is_present for row in rows}

        return read

    def test_the_record_is_deleted(self, kept_after: Callable[..., dict[str, bool]]) -> None:
        assert kept_after(block(an_order(2), deletes=1, deleted_keys=["1"])) == {"1": False, "2": True}

    def test_a_block_sent_again_deletes_it_once(self, kept_after: Callable[..., dict[str, bool]]) -> None:
        deleting = block(deletes=1, deleted_keys=["1"], last=False)

        assert kept_after(deleting, deleting) == {"1": False}

    def test_a_record_back_in_a_later_block_is_kept(self, kept_after: Callable[..., dict[str, bool]]) -> None:
        assert kept_after(block(deletes=1, deleted_keys=["1"], last=False), block(an_order(1))) == {"1": True}

    def test_a_record_deleted_in_a_later_block_is_deleted(self, kept_after: Callable[..., dict[str, bool]]) -> None:
        changed = block(an_order(1, 20), last=False)

        assert kept_after(changed, block(deletes=1, deleted_keys=["1"])) == {"1": False}

    def test_a_key_no_record_can_have_is_nothing_to_delete(self, kept_after: Callable[..., dict[str, bool]]) -> None:
        assert kept_after(block(deletes=2, deleted_keys=["\0", "7"])) == {"1": True}

    def test_a_seal_part_of_the_way_never_moves_past_its_blocks_deletes(
        self, kept_after: Callable[..., dict[str, bool]]
    ) -> None:
        frames = block(an_order(2), deletes=1, deleted_keys=["1"])

        assert kept_after(frames, seal_every=1, seals=False) == {"1": False, "2": True}

    @pytest.mark.parametrize("read_too", [{}, {"skipped": ["1"]}], ids=["given", "skipped by a transform"])
    def test_a_block_that_gives_a_record_and_deletes_it_breaks_the_protocol(
        self, claimed: ClaimedTask, read: Read, package: Package, read_too: dict[str, object]
    ) -> None:
        given = () if read_too else (an_order(1),)
        host = ScriptedHost(block(*given, deletes=1, deleted_keys=["1"], **read_too), END)

        ending = run_read(host, claimed, ENGINE, read, package.request(), CHECKS, Customers())

        assert (ending.outcome, host.stopped_for) == ("lasting", "protocol")
        assert "a block both gives and deletes a record" in str(ending.reason)
