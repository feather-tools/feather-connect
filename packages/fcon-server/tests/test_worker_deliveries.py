"""A deliver task run by a worker (engine-tasks, decisions 6 and 7): its delivery sent through a host, the two ended together.

Each test records a package of its own whose route `warehouse` writes what it gets to the test's
folder, or misbehaves as a marker file there says; seals records into the dataset, which makes
the delivery and its deliver task; claims the task; and runs it with a real host. Every test
starts with no other tenant's task queued (`empty_queue`).
"""

import json
import logging
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from server_kit import Ledger

from fcon_server.connections.tokens import WaitForSignIn
from fcon_server.data.reading import start_read
from fcon_server.data.snapshot import SnapshotError
from fcon_server.data.versions import Dataset
from fcon_server.delivery import operating, order, recording
from fcon_server.delivery.ledger import StateMoveError
from fcon_server.delivery.left_behind import ROUTE_LEFT
from fcon_server.delivery.order import Started
from fcon_server.delivery.routes import RouteNotInCodeError
from fcon_server.delivery.sending import LeaseLostError as LeaseLostAttemptError
from fcon_server.delivery.sending import RecordsGoneError
from fcon_server.engine import sweeper
from fcon_server.engine.claims import ClaimedTask, claim
from fcon_server.engine.errors import LeaseLostError
from fcon_server.engine.settings import default_settings
from fcon_server.engine.sweeper import wake_missed_deliveries
from fcon_server.store.context import Context
from fcon_server.store.errors import BusyError
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store, Transaction
from fcon_server.worker import supervisor
from fcon_server.worker.deliveries import ATTEMPT_LEASE_LOST, run_deliver
from fcon_server.worker.hosts import Host, HostedCode, start_host
from fcon_server.worker.reads import RunningTask

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

ENGINE = default_settings()

DATASETS = """
import json, os, time
from dataclasses import replace
from pathlib import Path

import fcon_sdk as fc
from fcon_sdk.testing import MemorySource

FOLDER = Path(%(folder)r)


def _switched(name):
    # Whether the test put the marker file `name` in its folder.
    return (FOLDER / name).exists()


def _received(block, op):
    with (FOLDER / "received.jsonl").open("a", encoding="utf-8") as out:
        for change in block.changes:
            note = {"note": change.record["note"]} if change.record and "note" in change.record else {}
            out.write(json.dumps({"key": change.key, "op": op or change.op, "kind": block.kind, **note}) + "\\n")
    return fc.Outcomes.all_applied(block)


class Warehouse(fc.Destination):
    write_mode = "upsert"
    # Writes each change it gets to received.jsonl, unless a marker file says to misbehave.

    repeat_safe = "update_by_key"

    def write(self, ctx, block):
        if _switched("refuse"):
            raise fc.Fail("the warehouse is closed")
        if _switched("decline"):
            return fc.Outcomes({each.change_id: fc.Outcome("refused", reason="unknown order") for each in block.changes})
        if _switched("busy"):
            raise fc.Retry(reason="the warehouse is busy")
        if _switched("crash"):
            os._exit(70)
        if _switched("slow"):
            time.sleep(1.0)
        while _switched("hang"):
            (FOLDER / "writing").touch()
            time.sleep(0.1)
        return _received(block, None)

    def reverse(self, ctx, block):
        return _received(block, "reversed")


orders = fc.Dataset("orders", source=MemorySource([], key="id"), key="id", change=fc.Full())
orders_flow = fc.Flow("orders-copy", orders, to=[Warehouse("warehouse")])
notes = fc.Dataset("notes", source=MemorySource([], key="id"), key="id", change=fc.Full())


@orders_flow.route("warehouse").transform
def with_its_note(change, ctx):
    # An order that asks for its note gets it, looked up in the package's dataset "notes".
    if change.op != "delete" and change.record.get("inactive"):
        return fc.Delete()  # the route's own decision: an inactive order is not kept at the warehouse
    if change.op == "delete" or not change.record.get("noted"):
        return change
    note = ctx.lookup("notes").get(change.key)
    return replace(change, record={**change.record, "note": note["note"]})
"""


@dataclass(frozen=True)
class Id:
    id: UUID


@dataclass(frozen=True)
class TaskRow:
    state: str
    tries_spent: int
    host_crash_count: int
    wait_s: float
    row_version: int


@dataclass(frozen=True)
class Attempt:
    state: str
    error_message: str | None


_ENTRY = "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND name = %(name)s"
_TASK = """
    SELECT state, tries_spent, host_crash_count,
        extract(epoch FROM not_before - statement_timestamp())::float AS wait_s, row_version
    FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""
_TASK_ERRORS = """
    SELECT outcome AS state, error_message FROM fcon.task_attempt
    WHERE tenant_id = %(tenant_id)s AND task_id = %(id)s ORDER BY attempt
"""
_DELIVERY_ATTEMPTS = """
    SELECT state, error_message FROM fcon.delivery_attempt
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s ORDER BY number
"""


@dataclass
class Warehouse:
    """The test's package, its folder, and what the tests do to its route."""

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

    @property
    def ledger(self) -> Ledger:
        return Ledger(self.store, self.tenant, self.entry("orders"), self.entry("warehouse"))

    def seal(self, *ids: int, amount: int = 0) -> UUID:
        """Reads and seals orders of these ids and this amount; gives the route's newest delivery."""
        read = start_read(self.store, self.tenant, Dataset(self.entry("orders"), "id"))
        read.add([{"id": each, "amount": amount} for each in ids])
        read.seal()
        return self.ledger.deliveries()[-1]

    def claimed(self) -> ClaimedTask:
        with self.store.transaction(self.tenant) as tx:
            found = claim(tx, ENGINE, hosted=[(self.package, "1.0")], kinds=["deliver"])
        assert found is not None and found.kind == "deliver"
        return found

    def switch(self, name: str, on: bool = True) -> None:
        marker = self.folder / name
        if on:
            marker.touch()
        else:
            marker.unlink()

    def received(self) -> list[dict[str, str]]:
        sent = self.folder / "received.jsonl"
        if not sent.exists():
            return []
        return [json.loads(line) for line in sent.read_text(encoding="utf-8").splitlines()]

    def task(self, task_id: UUID) -> TaskRow:
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_one(TaskRow, _TASK, {"id": task_id})
        assert found is not None
        return found

    def task_errors(self, task_id: UUID) -> list[Attempt]:
        with self.store.transaction(self.tenant) as tx:
            return tx.fetch_all(Attempt, _TASK_ERRORS, {"id": task_id})

    def state(self, delivery_id: UUID) -> str:
        return self.ledger.read(delivery_id).state

    def attempts(self, delivery_id: UUID) -> list[Attempt]:
        with self.store.transaction(self.tenant) as tx:
            return tx.fetch_all(Attempt, _DELIVERY_ATTEMPTS, {"id": delivery_id})


@pytest.fixture
def warehouse(store: Store, tenant: Context, record_package: Callable[[str], HostedCode], tmp_path: Path) -> Warehouse:
    folder = tmp_path / "warehouse"
    folder.mkdir()
    return Warehouse(store, tenant, record_package(DATASETS % {"folder": str(folder)}), folder)


@pytest.fixture
def host(warehouse: Warehouse) -> Iterator[Host]:
    started = start_host(warehouse.code)
    yield started
    started.close()


def deliver(
    warehouse: Warehouse,
    claimed: ClaimedTask,
    host: Host,
    task: RunningTask | None = None,
    block_time_limit_s: float = 900.0,
) -> None:
    """Runs the claimed deliver task with no jitter in its waits."""
    running = task if task is not None else RunningTask(claimed, ENGINE)
    run_deliver(
        warehouse.store,
        warehouse.tenant,
        running,
        host,
        warehouse.code,
        jitter=lambda: 0.0,
        block_time_limit_s=block_time_limit_s,
    )


class TestTheLedgerSaysApplied:
    def test_the_delivery_is_applied_and_its_task_done(self, warehouse: Warehouse, host: Host):
        delivery_id = warehouse.seal(1, 2)
        claimed = warehouse.claimed()

        deliver(warehouse, claimed, host)

        assert [each["key"] for each in warehouse.received()] == ["1", "2"]
        assert (warehouse.state(delivery_id), warehouse.task(claimed.id).state) == ("applied", "done")

    def test_a_route_transforms_lookup_reads_the_packages_other_dataset_as_stored(
        self, warehouse: Warehouse, host: Host
    ):
        notes = start_read(warehouse.store, warehouse.tenant, Dataset(warehouse.entry("notes"), "id"))
        notes.add([{"id": 1, "note": "gift"}])
        notes.seal()
        orders = start_read(warehouse.store, warehouse.tenant, Dataset(warehouse.entry("orders"), "id"))
        orders.add([{"id": 1, "noted": True}])
        orders.seal()

        deliver(warehouse, warehouse.claimed(), host)

        assert [each.get("note") for each in warehouse.received()] == ["gift"]

    def test_a_reverse_is_sent_and_its_task_done(self, warehouse: Warehouse, host: Host):
        delivery_id = warehouse.seal(1)
        deliver(warehouse, warehouse.claimed(), host)
        warehouse.ledger.move(delivery_id, "reversing")
        claimed = warehouse.claimed()

        deliver(warehouse, claimed, host)

        assert warehouse.received()[-1] == {"key": "1", "op": "reversed", "kind": "changes"}
        assert (warehouse.state(delivery_id), warehouse.task(claimed.id).state) == ("reversed", "done")

    def test_one_line_is_logged_naming_the_tenant_task_delivery_and_route(
        self, warehouse: Warehouse, host: Host, caplog: pytest.LogCaptureFixture
    ):
        delivery_id = warehouse.seal(1)
        claimed = warehouse.claimed()

        with caplog.at_level(logging.INFO, logger="fcon.worker"):
            deliver(warehouse, claimed, host)

        assert (
            f"tenant {claimed.tenant_id}: deliver task {claimed.id} of delivery {delivery_id}, route warehouse, done"
            in caplog.text
        )
        assert str(claimed.claim_token) not in caplog.text

    def test_a_block_whose_changes_the_route_holds_newer_is_done_without_calling_the_destination(
        self, warehouse: Warehouse, host: Host, database_url: str
    ):
        warehouse.seal(1)
        deliver(warehouse, warehouse.claimed(), host)
        with psycopg.connect(database_url) as connection:  # the route took key 1 at a later commit meanwhile
            connection.execute(
                "UPDATE fcon.cross_reference SET applied_commit = 99 WHERE route_id = %(id)s",
                {"id": warehouse.entry("warehouse")},
            )
        delivery_id = warehouse.seal(1, amount=2)
        claimed = warehouse.claimed()

        deliver(warehouse, claimed, host)

        assert (warehouse.state(delivery_id), len(warehouse.received())) == ("applied", 1)


class TestTheLedgerSaysFailed:
    def test_a_lasting_error_fails_the_delivery_and_its_task_saying_why(self, warehouse: Warehouse, host: Host):
        delivery_id = warehouse.seal(1)
        warehouse.switch("refuse")
        claimed = warehouse.claimed()

        deliver(warehouse, claimed, host)

        assert warehouse.attempts(delivery_id) == [Attempt("failed", "the warehouse is closed")]
        assert warehouse.state(delivery_id) == "failed"
        assert warehouse.task_errors(claimed.id) == [Attempt("failed", "the warehouse is closed")]

    def test_a_passing_error_at_the_routes_last_try_fails_both(
        self, warehouse: Warehouse, host: Host, set_setting: Callable[[Context, UUID, str, str], None]
    ):
        set_setting(warehouse.tenant, warehouse.entry("warehouse"), "tries", "1")
        delivery_id = warehouse.seal(1)
        warehouse.switch("busy")
        claimed = warehouse.claimed()

        deliver(warehouse, claimed, host)

        assert (warehouse.state(delivery_id), warehouse.task(claimed.id).state) == ("failed", "failed")

    def test_a_retried_task_of_a_failed_delivery_moves_it_to_waiting_first(
        self, warehouse: Warehouse, host: Host, force_task: Callable[..., None]
    ):
        delivery_id = warehouse.seal(1)
        warehouse.switch("refuse")
        claimed = warehouse.claimed()
        deliver(warehouse, claimed, host)
        warehouse.switch("refuse", on=False)
        force_task(warehouse.tenant, claimed.id, state="queued")  # an operator's `fcon retry`

        deliver(warehouse, warehouse.claimed(), host)

        assert (warehouse.state(delivery_id), warehouse.task(claimed.id).state) == ("applied", "done")

    def test_a_task_retried_after_the_sweeper_failed_it_sends_its_delivery(
        self, warehouse: Warehouse, host: Host, force_task: Callable[..., None]
    ):
        delivery_id = warehouse.seal(1)
        warehouse.switch("busy")
        claimed = warehouse.claimed()
        deliver(warehouse, claimed, host)  # an earlier attempt, tried again
        warehouse.switch("busy", on=False)
        force_task(warehouse.tenant, claimed.id, state="claimed")  # claimed again, then its worker died three times
        with warehouse.store.transaction(warehouse.tenant) as tx:  # its worker died three times: no attempt written
            recording.fail_unstarted(tx, delivery_id, recording.WORKER_DIED)
        force_task(warehouse.tenant, claimed.id, state="queued", not_before=datetime.now(UTC))  # an operator's retry

        deliver(warehouse, warehouse.claimed(), host)

        assert (warehouse.state(delivery_id), warehouse.task(claimed.id).state) == ("applied", "done")

    def test_a_delivery_failed_by_another_sender_while_its_task_waited_is_not_sent_again(
        self, warehouse: Warehouse, host: Host
    ):
        delivery_id = warehouse.seal(1)
        warehouse.ledger.move(delivery_id, "applying", "failed")  # as another sender would
        claimed = warehouse.claimed()

        deliver(warehouse, claimed, host)

        assert (warehouse.state(delivery_id), warehouse.task(claimed.id).state) == ("failed", "cancelled")
        assert warehouse.received() == []


class TestTheLedgerSaysTriedAgain:
    def test_a_passing_error_queues_the_task_spending_no_try(self, warehouse: Warehouse, host: Host):
        delivery_id = warehouse.seal(1)
        warehouse.switch("busy")
        claimed = warehouse.claimed()

        deliver(warehouse, claimed, host)

        task = warehouse.task(claimed.id)
        assert (task.state, task.tries_spent) == ("queued", 0)
        assert 55 < task.wait_s <= 60
        assert warehouse.attempts(delivery_id) == [Attempt("retried", "the warehouse is busy")]
        assert warehouse.state(delivery_id) == "applying"

    def test_the_wait_grows_with_the_deliverys_tries(
        self, warehouse: Warehouse, host: Host, force_task: Callable[..., None]
    ):
        warehouse.seal(1)
        warehouse.switch("busy")
        claimed = warehouse.claimed()
        deliver(warehouse, claimed, host)
        force_task(warehouse.tenant, claimed.id, not_before=datetime.now(UTC) - timedelta(minutes=1))  # time passes

        deliver(warehouse, warehouse.claimed(), host)

        assert 115 < warehouse.task(claimed.id).wait_s <= 120


class TestTheLedgerSaysWait:
    def test_a_delivery_behind_a_failed_one_waits_for_it_taking_no_place_until_it_is_skipped(
        self, warehouse: Warehouse, host: Host
    ):
        failed = warehouse.seal(1)
        warehouse.switch("refuse")
        deliver(warehouse, warehouse.claimed(), host)
        later = warehouse.seal(1, 2)
        claimed = warehouse.claimed()

        deliver(warehouse, claimed, host)

        task = warehouse.task(claimed.id)
        assert (task.state, task.tries_spent, warehouse.state(later)) == ("waiting", 0, "waiting")
        warehouse.ledger.run(lambda tx: operating.skip(tx, failed, "checked at the warehouse"))
        assert (warehouse.task(claimed.id).state, warehouse.task(claimed.id).wait_s <= 0) == ("queued", True)

    def test_a_delivery_behind_one_still_to_go_is_woken_once_that_one_is_applied(
        self, warehouse: Warehouse, host: Host
    ):
        warehouse.seal(1)
        first = warehouse.claimed()  # the earlier delivery's task, claimed and not yet run
        warehouse.seal(1, 2)
        claimed = warehouse.claimed()

        deliver(warehouse, claimed, host)

        assert warehouse.task(claimed.id).state == "waiting"
        deliver(warehouse, first, host)
        assert (warehouse.task(claimed.id).state, warehouse.task(claimed.id).wait_s <= 0) == ("queued", True)

    def test_a_delivery_whose_wake_was_missed_is_woken_by_the_sweeper_once_nothing_holds_it_up(
        self, warehouse: Warehouse, host: Host, force_task: Callable[..., None], force_delivery: Callable[..., None]
    ):
        failed = warehouse.seal(1)
        warehouse.switch("refuse")
        deliver(warehouse, warehouse.claimed(), host)
        warehouse.seal(1, 2)
        claimed = warehouse.claimed()
        deliver(warehouse, claimed, host)
        sweep = lambda: wake_missed_deliveries(warehouse.ledger.store, warehouse.tenant)

        force_task(warehouse.tenant, claimed.id, updated_at=datetime.now(UTC) - timedelta(minutes=1))
        sweep()
        assert warehouse.task(claimed.id).state == "waiting"  # the failed one still holds it up
        force_delivery(warehouse.tenant, failed, state="skipped")  # skipped by a way that woke nothing
        sweep()
        assert warehouse.task(claimed.id).state == "queued"

    def test_a_sweep_leaves_a_task_that_ran_and_waits_again_since_it_looked(
        self, warehouse: Warehouse, host: Host, monkeypatch: pytest.MonkeyPatch, force_task: Callable[..., None]
    ):
        warehouse.seal(1)
        warehouse.claimed()  # the earlier delivery's task, claimed and not yet run
        warehouse.seal(1, 2)
        claimed = warehouse.claimed()
        deliver(warehouse, claimed, host)
        looked = warehouse.task(claimed.id).row_version

        def stale_scan(*_: object) -> list[object]:  # it ran, and parked for a budget, after the sweep looked
            force_task(warehouse.tenant, claimed.id, waiting_reason="budget", row_version=looked + 2)
            return [sweeper._ParkedTask(warehouse.tenant.tenant_id, claimed.id, looked)]  # pyright: ignore[reportPrivateUsage]

        monkeypatch.setattr(sweeper, "_scan", stale_scan)
        sweeper.wake_missed_deliveries(warehouse.ledger.store, warehouse.tenant)

        assert warehouse.task(claimed.id).state == "waiting"

    def test_a_paused_route_waits_until_the_pause_ends_at_most_the_longest_wait(
        self, warehouse: Warehouse, host: Host, set_setting: Callable[[Context, UUID, str, str], None]
    ):
        set_setting(warehouse.tenant, warehouse.entry("warehouse"), "paused-until", "2999-01-01T00:00:00+00:00")
        warehouse.seal(1)
        claimed = warehouse.claimed()

        deliver(warehouse, claimed, host)

        task = warehouse.task(claimed.id)
        assert (task.state, task.tries_spent) == ("queued", 0)
        assert 14 * 60 < task.wait_s <= 15 * 60

    def test_a_delivery_another_sender_holds_waits(self, warehouse: Warehouse, host: Host):
        delivery_id = warehouse.seal(1)
        warehouse.ledger.run(lambda tx: order.start(tx, delivery_id, timedelta(minutes=5)))
        claimed = warehouse.claimed()

        deliver(warehouse, claimed, host)

        assert (warehouse.task(claimed.id).state, warehouse.received()) == ("queued", [])


class TestTheLedgerSaysItCannotStart:
    def test_a_skipped_delivery_cancels_its_task(self, warehouse: Warehouse, host: Host):
        delivery_id = warehouse.seal(1)
        warehouse.ledger.move(delivery_id, "skipped")
        claimed = warehouse.claimed()

        deliver(warehouse, claimed, host)

        assert (warehouse.task(claimed.id).state, warehouse.received()) == ("cancelled", [])

    def test_a_delivery_applied_meanwhile_ends_its_task_done(self, warehouse: Warehouse, host: Host):
        delivery_id = warehouse.seal(1)
        warehouse.ledger.apply(delivery_id)  # as another sender would
        claimed = warehouse.claimed()

        deliver(warehouse, claimed, host)

        assert (warehouse.task(claimed.id).state, warehouse.received()) == ("done", [])

    def test_a_delivery_back_to_waiting_after_its_start_was_refused_is_tried_again(
        self, warehouse: Warehouse, host: Host, monkeypatch: pytest.MonkeyPatch
    ):
        delivery_id = warehouse.seal(1)
        claimed = warehouse.claimed()

        def refused(
            *_: object, **__: object
        ) -> None:  # held when it was asked to start, approved before the task ended
            raise StateMoveError("a held delivery cannot start")

        monkeypatch.setattr("fcon_server.delivery.order.start", refused)

        deliver(warehouse, claimed, host)

        task = warehouse.task(claimed.id)
        assert (warehouse.state(delivery_id), task.state, task.tries_spent) == ("waiting", "queued", 0)


class TestAHostThatCrashes:
    def test_a_crash_ends_the_attempt_and_is_counted_on_the_task(self, warehouse: Warehouse, host: Host):
        delivery_id = warehouse.seal(1)
        warehouse.switch("crash")
        claimed = warehouse.claimed()

        deliver(warehouse, claimed, host)

        task = warehouse.task(claimed.id)
        assert (task.state, task.host_crash_count, host.is_spent) == ("queued", 1, True)
        assert warehouse.attempts(delivery_id) == [Attempt("retried", "its package crashed")]
        assert warehouse.state(delivery_id) == "applying"

    def test_the_third_crash_fails_the_task_and_the_delivery(
        self, warehouse: Warehouse, host: Host, force_task: Callable[..., None]
    ):
        delivery_id = warehouse.seal(1)
        warehouse.switch("crash")
        claimed = warehouse.claimed()
        force_task(warehouse.tenant, claimed.id, host_crash_count=2)

        deliver(warehouse, claimed, host)

        assert (warehouse.task(claimed.id).state, warehouse.state(delivery_id)) == ("failed", "failed")

    def test_a_crash_at_the_routes_last_try_fails_both(
        self, warehouse: Warehouse, host: Host, set_setting: Callable[[Context, UUID, str, str], None]
    ):
        set_setting(warehouse.tenant, warehouse.entry("warehouse"), "tries", "1")
        delivery_id = warehouse.seal(1)
        warehouse.switch("crash")
        claimed = warehouse.claimed()

        deliver(warehouse, claimed, host)

        assert (warehouse.task(claimed.id).state, warehouse.state(delivery_id)) == ("failed", "failed")

    def test_a_block_over_its_time_limit_is_a_passing_error(self, warehouse: Warehouse, host: Host):
        delivery_id = warehouse.seal(1)
        warehouse.switch("hang")
        claimed = warehouse.claimed()

        deliver(warehouse, claimed, host, block_time_limit_s=1.0)

        assert warehouse.attempts(delivery_id) == [Attempt("retried", "over its time limit")]
        assert (warehouse.task(claimed.id).state, warehouse.task(claimed.id).host_crash_count) == ("queued", 0)

    def test_the_time_limit_is_each_blocks_so_a_delivery_of_many_blocks_goes(
        self, warehouse: Warehouse, host: Host, set_setting: Callable[[Context, UUID, str, str], None]
    ):
        set_setting(warehouse.tenant, warehouse.entry("warehouse"), "batch-size", "1")
        delivery_id = warehouse.seal(1, 2, 3)
        warehouse.switch("slow")
        claimed = warehouse.claimed()

        deliver(warehouse, claimed, host, block_time_limit_s=2.5)  # 3 blocks of 1 s each

        assert (warehouse.state(delivery_id), len(warehouse.received())) == ("applied", 3)


class TestALostLease:
    def test_a_task_whose_lease_was_lost_writes_nothing_of_its_end(self, warehouse: Warehouse, host: Host):
        delivery_id = warehouse.seal(1)
        stale = replace(warehouse.claimed(), claim_token=new_id())

        with pytest.raises(LeaseLostError):
            deliver(warehouse, stale, host)

        assert (warehouse.state(delivery_id), warehouse.task(stale.id).state) == ("applying", "claimed")

    def test_a_task_its_renewal_gave_up_writes_nothing(self, warehouse: Warehouse, host: Host):
        delivery_id = warehouse.seal(1)
        warehouse.switch("hang")
        claimed = warehouse.claimed()
        task = RunningTask(claimed, ENGINE)

        def give_up() -> None:
            task.given_up.set()
            host.stop("lease_lost")

        threading.Timer(1.0, give_up).start()

        deliver(warehouse, claimed, host, task)

        assert warehouse.attempts(delivery_id) == [Attempt("running", None)]
        assert warehouse.task(claimed.id).state == "claimed"

    def test_an_attempt_whose_lease_was_lost_queues_the_task_spending_no_try(
        self, warehouse: Warehouse, host: Host, database_url: str
    ):
        delivery_id = warehouse.seal(1)
        warehouse.switch("hang")
        claimed = warehouse.claimed()

        def lose_the_attempts_lease() -> None:
            deadline = time.monotonic() + 10
            while not (warehouse.folder / "writing").exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            with psycopg.connect(database_url) as connection:
                connection.execute(
                    "UPDATE fcon.delivery_attempt SET lease_ends_at = statement_timestamp() - interval '1 second'"
                    " WHERE delivery_id = %(id)s",
                    {"id": delivery_id},
                )
            warehouse.switch("hang", on=False)

        threading.Thread(target=lose_the_attempts_lease).start()

        deliver(warehouse, claimed, host)

        assert warehouse.attempts(delivery_id) == [Attempt("running", None)]  # its next start ends it crashed
        assert (warehouse.task(claimed.id).state, warehouse.task(claimed.id).tries_spent) == ("queued", 0)
        assert warehouse.task_errors(claimed.id) == [Attempt("retried", ATTEMPT_LEASE_LOST)]


class TestWhatCannotBeRead:
    def test_a_slice_that_can_no_longer_be_read_fails_the_delivery_and_the_task(
        self, warehouse: Warehouse, host: Host, monkeypatch: pytest.MonkeyPatch
    ):
        delivery_id = warehouse.seal(1)
        claimed = warehouse.claimed()

        def unreadable(*_: object, **__: object) -> None:
            raise SnapshotError("the base of commit 1 expired")

        monkeypatch.setattr("fcon_server.delivery.order.start", unreadable)

        deliver(warehouse, claimed, host)

        assert warehouse.task_errors(claimed.id) == [Attempt("failed", "the base of commit 1 expired")]
        assert warehouse.state(delivery_id) == "failed"  # so the route and slice do not wait behind it for ever
        assert warehouse.attempts(delivery_id) == [Attempt("failed", "the base of commit 1 expired")]

    def test_records_that_can_no_longer_be_read_fail_the_attempt_and_the_task(
        self, warehouse: Warehouse, host: Host, monkeypatch: pytest.MonkeyPatch
    ):
        delivery_id = warehouse.seal(1)
        claimed = warehouse.claimed()

        def gone(*_: object) -> None:
            raise RecordsGoneError("the record 1 is in version 1, which is lost")

        monkeypatch.setattr("fcon_server.delivery.sending.block_changes", gone)

        deliver(warehouse, claimed, host)

        assert warehouse.attempts(delivery_id) == [Attempt("failed", "the record 1 is in version 1, which is lost")]
        assert (warehouse.state(delivery_id), warehouse.task(claimed.id).state) == ("failed", "failed")


class TestARouteThatLeftTheCode:
    """Its flow stayed, or its task had started, as a version without the route was switched on (issue 179)."""

    def leave(self, warehouse: Warehouse) -> None:
        """The package's route leaves the code, as a switch to a version without it writes."""
        with warehouse.store.transaction(warehouse.tenant) as tx:
            tx.execute(
                "UPDATE fcon.catalog_entry SET is_in_code = false WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
                {"id": warehouse.entry("warehouse")},
            )

    def test_its_waiting_delivery_is_skipped_and_the_task_cancelled(self, warehouse: Warehouse, host: Host):
        delivery_id = warehouse.seal(1)
        claimed = warehouse.claimed()
        self.leave(warehouse)

        deliver(warehouse, claimed, host)

        found = warehouse.ledger.read(delivery_id)
        assert (found.state, found.reason) == ("skipped", ROUTE_LEFT)
        assert (warehouse.task(claimed.id).state, warehouse.received()) == ("cancelled", [])

    def test_its_old_connection_is_not_asked_to_sign_in(
        self, warehouse: Warehouse, host: Host, monkeypatch: pytest.MonkeyPatch
    ):
        """A connection waiting for its sign-in would put the task off again and again, for a route that is gone."""
        delivery_id = warehouse.seal(1)
        claimed = warehouse.claimed()
        self.leave(warehouse)

        def waits(*_: object) -> WaitForSignIn:
            return WaitForSignIn(timedelta(minutes=1))

        monkeypatch.setattr("fcon_server.worker.deliveries.connection_values", waits)

        deliver(warehouse, claimed, host)

        assert (warehouse.state(delivery_id), warehouse.task(claimed.id).state) == ("skipped", "cancelled")

    def test_one_whose_route_came_back_meanwhile_is_not_skipped(
        self, warehouse: Warehouse, host: Host, monkeypatch: pytest.MonkeyPatch
    ):
        """A switch back between the look and the skip counts on this delivery: it starts the route with no other."""
        delivery_id = warehouse.seal(1)
        claimed = warehouse.claimed()

        def gone(_: Transaction, route_id: UUID) -> None:
            raise RouteNotInCodeError(route_id)

        monkeypatch.setattr("fcon_server.worker.deliveries.route_in_code", gone)

        deliver(warehouse, claimed, host)

        assert (warehouse.state(delivery_id), warehouse.task(claimed.id).state) == ("waiting", "queued")

    def test_another_routes_leaving_is_not_taken_for_its_own(
        self, warehouse: Warehouse, host: Host, monkeypatch: pytest.MonkeyPatch
    ):
        warehouse.seal(1)
        claimed = warehouse.claimed()

        def another_gone(*_: object) -> None:
            raise RouteNotInCodeError(new_id())

        monkeypatch.setattr("fcon_server.delivery.outgoing.change_block", another_gone)

        deliver(warehouse, claimed, host)

        assert warehouse.task(claimed.id).state == "claimed"  # the sweeper's, which gives up at the third claim

    def test_one_another_sender_is_sending_is_asked_again_later(self, warehouse: Warehouse, host: Host):
        delivery_id = warehouse.seal(1)
        warehouse.ledger.started(delivery_id)  # another sender: its attempt's lease is live
        claimed = warehouse.claimed()
        self.leave(warehouse)

        deliver(warehouse, claimed, host)

        assert (warehouse.state(delivery_id), warehouse.task(claimed.id).state) == ("applying", "queued")


def test_an_error_of_the_hubs_own_leaves_the_task_to_the_sweeper(
    warehouse: Warehouse, host: Host, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    warehouse.seal(1)
    claimed = warehouse.claimed()

    def broken(*_: object) -> None:
        raise RuntimeError("a bug")

    monkeypatch.setattr("fcon_server.delivery.outgoing.change_block", broken)

    with caplog.at_level(logging.INFO, logger="fcon.worker"):
        deliver(warehouse, claimed, host)

    assert (warehouse.task(claimed.id).state, host.is_spent) == ("claimed", True)
    assert f"task {claimed.id}: given up, an unexpected RuntimeError" in caplog.text


class TestADatabaseError:
    def test_while_recording_a_block_ends_the_attempt_and_queues_the_task_spending_no_try(
        self, warehouse: Warehouse, host: Host, monkeypatch: pytest.MonkeyPatch
    ):
        delivery_id = warehouse.seal(1)
        claimed = warehouse.claimed()

        def busy(*_: object, **__: object) -> None:
            raise BusyError

        monkeypatch.setattr("fcon_server.delivery.recording.block_done", busy)

        deliver(warehouse, claimed, host)

        task = warehouse.task(claimed.id)
        assert (task.state, task.tries_spent) == ("queued", 0)
        assert warehouse.attempts(delivery_id) == [Attempt("retried", "the database failed: busy, try again")]
        assert warehouse.state(delivery_id) == "applying"

    def test_before_the_delivery_started_queues_the_task_spending_no_try(
        self, warehouse: Warehouse, host: Host, monkeypatch: pytest.MonkeyPatch
    ):
        delivery_id = warehouse.seal(1)
        claimed = warehouse.claimed()

        def busy(*_: object, **__: object) -> None:
            raise BusyError

        monkeypatch.setattr("fcon_server.delivery.order.start", busy)

        deliver(warehouse, claimed, host)

        task = warehouse.task(claimed.id)
        assert (task.state, task.tries_spent, warehouse.state(delivery_id)) == ("queued", 0, "waiting")
        assert warehouse.task_errors(claimed.id) == [Attempt("retried", "the database failed: busy, try again")]

    def test_once_the_attempts_lease_is_lost_too_only_queues_the_task(
        self, warehouse: Warehouse, host: Host, monkeypatch: pytest.MonkeyPatch, database_url: str
    ):
        delivery_id = warehouse.seal(1)
        claimed = warehouse.claimed()

        def busy_and_late(*_: object, **__: object) -> None:
            with psycopg.connect(database_url) as connection:  # the attempt's lease ran out meanwhile
                connection.execute(
                    "UPDATE fcon.delivery_attempt SET lease_ends_at = statement_timestamp() - interval '1 second'"
                    " WHERE delivery_id = %(id)s",
                    {"id": delivery_id},
                )
            raise BusyError

        monkeypatch.setattr("fcon_server.delivery.recording.block_done", busy_and_late)

        deliver(warehouse, claimed, host)

        assert warehouse.attempts(delivery_id) == [Attempt("running", None)]  # its next start ends it crashed
        assert (warehouse.task(claimed.id).state, warehouse.task(claimed.id).tries_spent) == ("queued", 0)


class TestAVersionLost:
    """A version whose stored blocks are gone, as after a restore that left them out, is marked lost when used (#267)."""

    @staticmethod
    def blocks_removed(warehouse: Warehouse, delivery_id: UUID) -> UUID:
        version_id = warehouse.ledger.read(delivery_id).version_id
        assert version_id is not None
        with warehouse.store.transaction(warehouse.tenant) as tx:
            tx.execute(
                "DELETE FROM fcon.record_block WHERE tenant_id = %(tenant_id)s AND version_id = %(id)s",
                {"id": version_id},
            )
        return version_id

    def test_its_delivery_is_lost_saying_what_to_do_and_nothing_is_sent(self, warehouse: Warehouse, host: Host):
        delivery_id = warehouse.seal(1, 2)
        self.blocks_removed(warehouse, delivery_id)
        claimed = warehouse.claimed()

        deliver(warehouse, claimed, host)

        lost = warehouse.ledger.read(delivery_id)
        assert (lost.state, warehouse.received(), warehouse.task(claimed.id).state) == ("lost", [], "failed")
        assert lost.reason is not None and "only when they change at the source" in lost.reason
        [error] = warehouse.task_errors(claimed.id)
        assert error.error_message is not None and "is lost: its stored records are gone" in error.error_message

    def test_gone_once_it_started_its_delivery_ends_lost_and_nothing_is_sent(
        self, warehouse: Warehouse, host: Host, monkeypatch: pytest.MonkeyPatch
    ):
        delivery_id = warehouse.seal(1)
        claimed = warehouse.claimed()
        start = order.start

        def start_then_gone(*args: Any, **kwargs: Any) -> object:
            started = start(*args, **kwargs)
            self.blocks_removed(warehouse, delivery_id)  # between the start's transaction and the first block's
            return started

        monkeypatch.setattr("fcon_server.delivery.order.start", start_then_gone)

        deliver(warehouse, claimed, host)

        assert (warehouse.state(delivery_id), warehouse.received()) == ("lost", [])


def test_a_retried_task_whose_failed_deliverys_slice_cannot_be_read_fails_again(
    warehouse: Warehouse, host: Host, monkeypatch: pytest.MonkeyPatch, force_task: Callable[..., None]
):
    delivery_id = warehouse.seal(1)
    warehouse.switch("refuse")
    claimed = warehouse.claimed()
    deliver(warehouse, claimed, host)
    force_task(warehouse.tenant, claimed.id, state="queued")  # an operator's `fcon retry`

    def unreadable(*_: object, **__: object) -> None:
        raise SnapshotError("the base of commit 1 expired")

    monkeypatch.setattr("fcon_server.delivery.order.start", unreadable)

    deliver(warehouse, warehouse.claimed(), host)

    assert (warehouse.state(delivery_id), warehouse.task(claimed.id).state) == ("failed", "failed")
    assert warehouse.task_errors(claimed.id)[-1] == Attempt("failed", "the base of commit 1 expired")


def test_the_hosts_output_is_counted_afresh_for_each_deliver_task(warehouse: Warehouse, host: Host):
    warehouse.seal(1)
    claimed = warehouse.claimed()
    host.process.lines_logged = 99  # what an earlier task's package printed

    deliver(warehouse, claimed, host)

    assert host.process.lines_logged == 0


def test_records_gone_once_the_attempts_lease_is_lost_only_queue_the_task(
    warehouse: Warehouse, host: Host, monkeypatch: pytest.MonkeyPatch
):
    warehouse.seal(1)
    claimed = warehouse.claimed()

    def gone(*_: object) -> None:
        raise RecordsGoneError("the record 1 is in version 1, which is lost")

    def late(_: object, attempt: Started, *__: object, **___: object) -> None:  # its lease ran out meanwhile
        raise LeaseLostAttemptError(attempt)

    monkeypatch.setattr("fcon_server.delivery.sending.block_changes", gone)
    monkeypatch.setattr("fcon_server.delivery.recording.fail", late)

    deliver(warehouse, claimed, host)

    assert (warehouse.task(claimed.id).state, warehouse.task(claimed.id).tries_spent) == ("queued", 0)


def test_a_database_error_reading_the_route_queues_the_task(
    warehouse: Warehouse, host: Host, monkeypatch: pytest.MonkeyPatch
):
    warehouse.seal(1)
    claimed = warehouse.claimed()

    def busy(*_: object, **__: object) -> None:
        raise BusyError

    monkeypatch.setattr("fcon_server.worker.deliveries._request", busy)

    deliver(warehouse, claimed, host)

    assert (warehouse.task(claimed.id).state, warehouse.task(claimed.id).tries_spent) == ("queued", 0)


def test_a_database_that_kept_failing_past_the_limit_fails_the_task_and_its_delivery_saying_what_to_do(
    warehouse: Warehouse, host: Host, monkeypatch: pytest.MonkeyPatch, force_task: Callable[..., None]
):
    delivery_id = warehouse.seal(1)
    claimed = warehouse.claimed()
    force_task(warehouse.tenant, claimed.id, database_failing_since=datetime.now(UTC) - timedelta(minutes=20))

    def busy(*_: object, **__: object) -> None:
        raise BusyError

    monkeypatch.setattr("fcon_server.worker.deliveries._request", busy)

    deliver(warehouse, claimed, host)

    assert (warehouse.task(claimed.id).state, warehouse.state(delivery_id)) == ("failed", "failed")
    assert "the database kept failing for 20 minutes" in str(warehouse.attempts(delivery_id)[-1].error_message)


def test_a_deliver_task_the_supervisor_sees_end_on_a_database_error_is_given_up_to_the_sweeper(
    warehouse: Warehouse, caplog: pytest.LogCaptureFixture
):
    warehouse.seal(1)
    claimed = warehouse.claimed()

    with caplog.at_level(logging.WARNING, logger="fcon.worker"):
        supervisor._after_database_error(warehouse.store, warehouse.tenant, claimed, ENGINE, BusyError())  # pyright: ignore[reportPrivateUsage]

    assert warehouse.task(claimed.id).state == "claimed"  # its delivery is ended with it by its own run
    assert f"task {claimed.id}: given up" in caplog.text


def test_a_database_that_kept_failing_fails_the_task_and_leaves_a_delivery_no_longer_to_go(
    warehouse: Warehouse,
    host: Host,
    monkeypatch: pytest.MonkeyPatch,
    force_task: Callable[..., None],
    force_delivery: Callable[..., None],
):
    delivery_id = warehouse.seal(1)
    claimed = warehouse.claimed()
    force_task(warehouse.tenant, claimed.id, database_failing_since=datetime.now(UTC) - timedelta(minutes=20))
    force_delivery(warehouse.tenant, delivery_id, state="skipped")  # an operator skipped it meanwhile

    def busy(*_: object, **__: object) -> None:
        raise BusyError

    monkeypatch.setattr("fcon_server.worker.deliveries._request", busy)

    deliver(warehouse, claimed, host)

    assert (warehouse.task(claimed.id).state, warehouse.state(delivery_id)) == ("failed", "skipped")


def test_a_database_that_kept_failing_as_the_delivery_moved_queues_the_task(
    warehouse: Warehouse, host: Host, monkeypatch: pytest.MonkeyPatch, force_task: Callable[..., None]
):
    warehouse.seal(1)
    claimed = warehouse.claimed()
    force_task(warehouse.tenant, claimed.id, database_failing_since=datetime.now(UTC) - timedelta(minutes=20))

    def busy(*_: object, **__: object) -> None:
        raise BusyError

    def moved(*_: object, **__: object) -> None:  # an operator moved it as the worker failed it
        raise StateMoveError("a delivery cannot move from held to applying")

    monkeypatch.setattr("fcon_server.worker.deliveries._request", busy)
    monkeypatch.setattr("fcon_server.delivery.recording.fail_unstarted", moved)

    deliver(warehouse, claimed, host)

    assert (warehouse.task(claimed.id).state, warehouse.task(claimed.id).tries_spent) == ("queued", 0)


def test_an_unreadable_slice_of_a_delivery_moved_meanwhile_only_queues_the_task(
    warehouse: Warehouse, host: Host, monkeypatch: pytest.MonkeyPatch
):
    warehouse.seal(1)
    claimed = warehouse.claimed()

    def unreadable(*_: object, **__: object) -> None:
        raise SnapshotError("the base of commit 1 expired")

    def moved(*_: object, **__: object) -> None:  # an operator moved it as the worker failed it
        raise StateMoveError("a delivery cannot move from held to applying")

    monkeypatch.setattr("fcon_server.delivery.order.start", unreadable)
    monkeypatch.setattr("fcon_server.delivery.recording.fail_unstarted", moved)

    deliver(warehouse, claimed, host)

    assert (warehouse.task(claimed.id).state, warehouse.task(claimed.id).tries_spent) == ("queued", 0)


# -- a change sent that nothing went out for replaces the older set-aside record of its key (#207) ---------


def set_aside_states(warehouse: Warehouse) -> list[str]:
    with warehouse.store.transaction(warehouse.tenant) as tx:
        return [
            row.state
            for row in tx.fetch_all(
                SetAsideState,
                "SELECT state FROM fcon.set_aside_record WHERE tenant_id = %(tenant_id)s ORDER BY created_at",
                {},
            )
        ]


@dataclass(frozen=True)
class SetAsideState:
    state: str


def deliver_all(warehouse: Warehouse, host: Host) -> None:
    """Runs every deliver task that can be claimed, one after another, until none is left."""
    while True:
        with warehouse.store.transaction(warehouse.tenant) as tx:
            found = claim(tx, ENGINE, hosted=[(warehouse.package, "1.0")], kinds=["deliver"])
        if found is None:
            return
        deliver(warehouse, found, host)


def declined(warehouse: Warehouse, host: Host, record: dict[str, object]) -> None:
    """The warehouse refuses the record, so the route sets it aside."""
    warehouse.switch("decline")
    read = start_read(warehouse.store, warehouse.tenant, Dataset(warehouse.entry("orders"), "id"))
    read.add([record])
    read.seal()
    deliver_all(warehouse, host)
    warehouse.switch("decline", on=False)


def test_a_delete_with_nothing_at_the_destination_replaces_the_older_set_aside_record(warehouse: Warehouse, host: Host):
    """Nothing went out for the delete; a resend of the older record would bring the order back."""
    declined(warehouse, host, {"id": 1, "amount": 10})
    gone = start_read(warehouse.store, warehouse.tenant, Dataset(warehouse.entry("orders"), "id"))
    gone.add_deletes(["1"])  # the source says, by its id, order 1 is gone
    gone.seal()

    deliver_all(warehouse, host)

    assert (warehouse.received(), set_aside_states(warehouse)) == ([], ["replaced"])


def test_a_routes_own_delete_replaces_the_older_set_aside_record(warehouse: Warehouse, host: Host):
    """The route deletes the order, now inactive, that it never sent: the older record is replaced all the same."""
    declined(warehouse, host, {"id": 1, "amount": 10})
    read = start_read(warehouse.store, warehouse.tenant, Dataset(warehouse.entry("orders"), "id"))
    read.add([{"id": 1, "amount": 0, "inactive": True}])
    read.seal()

    deliver_all(warehouse, host)

    assert (warehouse.received(), set_aside_states(warehouse)) == ([], ["replaced"])
