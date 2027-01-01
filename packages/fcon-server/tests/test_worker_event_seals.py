"""A hosted seal task of a pushed slice, run by a worker (events-and-readiness, design decisions 3 and 4).

The task claims its slice's waiting events, hands the host the full events' records or the keys to
fetch, seals what came back, and marks the events: done with their version, back to waiting with
the schedule's wait, at most an hour, when their fetch or seal failed for now, set aside once the
dataset's `retry-for` has passed (after a host's crash, its fetch tries); set aside at once when the
seal, or their fetch batch, failed for good (the owner, 18-Dec-2026). A record's
newest event is kept (the owner's choice A, 17-Dec-2026): an older one is never sealed. The
package's code runs in a real host; its fetch reads the shop's records from a file the test owns.
"""

import json
import logging
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import cast
from uuid import UUID

import psycopg
import pytest

from fcon_sdk.core.partitions import Values
from fcon_server.budgets import BatchLimit, MustWait, take
from fcon_server.connections.for_tasks import TaskValues
from fcon_server.connections.tokens import HandedToken, SignInFailed, WaitForSignIn
from fcon_server.data.blocks import decode_records
from fcon_server.data.reading import Read, start_read
from fcon_server.engine.claims import ClaimedTask, claim
from fcon_server.engine.errors import LeaseLostError
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.settings import default_settings
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.events.claims import (
    FETCH_FAILED,
    RETRY_WAITS,
    SEAL_LOST,
    ClaimedEvent,
    claim_events,
    keep_newest,
    kept_marks,
    next_wait,
    release_earlier_claims,
    still_held,
)
from fcon_server.events.inbox import Event, pushed_dataset, store_events
from fcon_server.events.ordering import EventMark
from fcon_server.hosting import session
from fcon_server.hosting.process import Crash
from fcon_server.hosting.session import ReadEnding
from fcon_server.store.context import Context
from fcon_server.store.errors import StoreError
from fcon_server.store.ids import new_id
from fcon_server.store.tables import BUDGET
from fcon_server.store.transaction import Store, Transaction
from fcon_server.syncing import SyncAsked, SyncStarted, sync_records
from fcon_server.users.rights import Caller, Role
from fcon_server.worker.definitions import dataset_of, partition_of
from fcon_server.worker.event_seals import run_event_seal
from fcon_server.worker.hosts import Host, HostedCode, start_host
from fcon_server.worker.reads import RunningTask
from fcon_server.worker.seal_orphans import clean_up_seal_orphans

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

SEAL_TIME_LIMIT_S = 600.0
TEN = datetime(2026, 10, 18, 10, 0, tzinfo=UTC)
TEN_FIVE = datetime(2026, 10, 18, 10, 5, tzinfo=UTC)

CODE = """
import datetime
import json
import os
import pathlib
import time

import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination

HERE = pathlib.Path(__file__).parent


class Shop(fc.Source):
    # The shop, pushing its orders as events: nothing is read from it.
    pass


FAILURES = {  # what the shop's system raises for an order shop.json holds as one of these words
    "archived": fc.Fail("the order is archived"),
    "bug": TypeError("a bug in the fetch"),
    "busy-2h": fc.Retry(after=datetime.timedelta(hours=2)),
    "busy": fc.Retry(reason="the shop's system is busy"),
}


class ShopSystem(fc.Source):
    # The shop's system: an order as it is now, from shop.json, or the failure it names; down without it;
    # a process exit with the marker crash.

    def fetch(self, ctx, keys):
        if (HERE / "crash").exists():
            os._exit(70)
        if (HERE / "hang").exists():
            time.sleep(5)
        if not (HERE / "shop.json").exists():
            raise ConnectionError("the shop's system is down")
        held = json.loads((HERE / "shop.json").read_text())
        for key in keys:
            if isinstance(held.get(key), str):
                raise FAILURES[held[key]]
        yield fc.Block([held[key] for key in keys if key in held],
                       deletes=[fc.Deleted(key) for key in keys if key not in held], last=True)


orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Events())


@orders.transform
def checked(change, ctx):
    # An order whose status is "broken" cannot be taken.
    if change.record.get("status") == "broken":
        raise ValueError("the status is broken")
    if change.record.get("status") == "skipped":
        return fc.Skip
    if change.record.get("status") == "rekeyed":  # a slip: the record's key changed
        return fc.SourceChange(change.key, {**change.record, "order_id": 9999})
    return change


orders_flow = fc.Flow("orders-copy", orders, to=[MemoryDestination("orders-copy-destination")])
fetched = fc.Dataset("fetched", source=ShopSystem(), key="order_id", change=fc.Events())
fetched_flow = fc.Flow("fetched-copy", fetched, to=[MemoryDestination("fetched-copy-destination"),
                                                   fc.Route(MemoryDestination("fetched-copy-crm"), name="crm")])
strict = fc.Dataset("strict", source=Shop(), key="order_id", change=fc.Events(),
                    shape={"order_id": int, "status": str}, on_invalid="fail_version")
strict_flow = fc.Flow("strict-copy", strict, to=[MemoryDestination("strict-copy-destination")])
"""


@dataclass(frozen=True)
class Id:
    id: UUID


_ENTRY = "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND name = %(name)s"


@dataclass
class Shop:
    """The recorded package, its host, and what the test does to it."""

    store: Store
    tenant: Context
    code: HostedCode
    host: Host
    set_setting: Callable[[Context, UUID, str, str], None]
    database_url: str

    @property
    def package(self) -> str:
        return self.code.hosted.package

    def entry(self, name: str) -> UUID:
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_one(Id, _ENTRY, {"name": f"{self.package}.{name}"})
        assert found is not None
        return found.id

    def holds(self, records: dict[str, dict[str, object]] | None) -> None:
        """The shop's system holds these records, by key; None puts it down."""
        path = self.code.source / self.code.module / "shop.json"
        if records is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(json.dumps(records), encoding="utf-8")

    def crashes(self) -> None:
        (self.code.source / self.code.module / "crash").touch()

    def hangs(self) -> None:
        (self.code.source / self.code.module / "hang").touch()

    def push(self, dataset: str, *events: Event) -> None:
        """Stores the events, its flow switched on, and makes its seal task ready to claim at once."""
        with self.store.transaction(self.tenant) as tx:
            store_events(tx, pushed_dataset(tx, f"{self.package}.{dataset}"), list(events))
        self.ready_now()

    def push_only(self, dataset: str, *events: Event) -> None:
        """Stores the events and makes the queued seal tasks ready to claim at once, leaving events' claims as they are."""
        with self.store.transaction(self.tenant) as tx:
            store_events(tx, pushed_dataset(tx, f"{self.package}.{dataset}"), list(events))
        with psycopg.connect(self.database_url) as connection:
            connection.execute(
                "UPDATE fcon.task SET not_before = now() - interval '1 minute'"
                " WHERE tenant_id = %(tenant_id)s AND state = 'queued'",
                {"tenant_id": self.tenant.tenant_id},
            )

    def ready_now(self) -> None:
        """Every queued task and waiting event of the tenant may be claimed now."""
        with psycopg.connect(self.database_url) as connection:
            params = {"tenant_id": self.tenant.tenant_id}
            connection.execute(
                "UPDATE fcon.task SET not_before = now() - interval '1 minute'"
                " WHERE tenant_id = %(tenant_id)s AND state = 'queued'",
                params,
            )
            connection.execute(
                "UPDATE fcon.inbox_event SET not_before = NULL, claim_expires_at = now() - interval '1 minute'"
                " WHERE tenant_id = %(tenant_id)s AND state = 'waiting'",
                params,
            )

    def claimed(self) -> ClaimedTask:
        found = self.next_seal()
        assert found is not None
        assert found.is_hosted
        return found

    def next_seal(self) -> ClaimedTask | None:
        """Claims this shop's next seal task, or None; another tenant's left by a test before is passed over.

        The engine claims across tenants, and plan and seal tasks whatever the worker hosts: in a
        database other test files share, an unhosted seal task of theirs may come first.
        """
        while True:
            with self.store.transaction(self.tenant) as tx:
                found = claim(tx, default_settings(), hosted=[(self.package, "1.0")], kinds=["seal"])
            if found is None or found.tenant_id == self.tenant.tenant_id:
                return found

    def sealed(self, claimed: ClaimedTask | None = None) -> ClaimedTask:
        """Runs the next seal task, or the one given; gives it."""
        task = claimed or self.claimed()
        run_event_seal(
            self.store, self.tenant, RunningTask(task, default_settings()), self.host, self.code, SEAL_TIME_LIMIT_S
        )
        return task

    def push_and_seal(self, dataset: str, *events: Event) -> ClaimedTask:
        self.push(dataset, *events)
        return self.sealed()


@pytest.fixture
def shop(
    store: Store,
    tenant: Context,
    record_package: Callable[[str], HostedCode],
    set_setting: Callable[[Context, UUID, str, str], None],
    database_url: str,
) -> Iterator[Shop]:
    """The package recorded, its two flows switched on, a host of it running."""
    yield from running_shop(store, tenant, record_package, set_setting, database_url)


def running_shop(
    store: Store,
    tenant: Context,
    record_package: Callable[[str], HostedCode],
    set_setting: Callable[[Context, UUID, str, str], None],
    database_url: str,
) -> Iterator[Shop]:
    """The fixture `shop`'s work, for another test module's fixture of the same name."""
    code = record_package(CODE)
    host = start_host(code)
    shop = Shop(store, tenant, code, host, set_setting, database_url)
    for flow in ("orders-copy", "fetched-copy"):
        set_setting(tenant, shop.entry(flow), "on", "on")
    yield shop
    host.close()


def an_order(event_id: str, status: str, **marks: object) -> Event:
    return Event(event_id, record={"order_id": 1001, "status": status}, **marks)  # type: ignore[arg-type]


@dataclass(frozen=True)
class EventRow:
    event_id: str
    state: str
    tries: int
    is_older_than_kept: bool
    has_version: bool


_EVENTS = """
    SELECT event_id, state, tries, is_older_than_kept, version_id IS NOT NULL AS has_version FROM fcon.inbox_event
    WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s ORDER BY event_id
"""


def events(shop: Shop, dataset: str = "orders") -> list[EventRow]:
    with shop.store.transaction(shop.tenant) as tx:
        return tx.fetch_all(EventRow, _EVENTS, {"dataset_id": shop.entry(dataset)})


@dataclass(frozen=True)
class Data:
    data: bytes


_SEALED_RECORDS = """
    SELECT block.data FROM fcon.record_block AS block
    JOIN fcon.version AS version ON version.tenant_id = block.tenant_id AND version.id = block.version_id
    WHERE block.tenant_id = %(tenant_id)s AND version.tenant_id = %(tenant_id)s AND version.dataset_id = %(dataset_id)s
        AND version.state = 'sealed' AND block.kind = 'records'
    ORDER BY version.commit_number, block.number
"""


def sealed_records(shop: Shop, dataset: str = "orders") -> list[tuple[object, bool]]:
    """Each record sealed, in commit order: its status, or whether it is a delete."""
    with shop.store.transaction(shop.tenant) as tx:
        blocks = tx.fetch_all(Data, _SEALED_RECORDS, {"dataset_id": shop.entry(dataset)})
    return [(each.fields.get("status"), each.is_deleted) for block in blocks for each in decode_records(block.data)]


@dataclass(frozen=True)
class State:
    state: str


def task_state(shop: Shop, task_id: UUID) -> str:
    with shop.store.transaction(shop.tenant) as tx:
        found = tx.fetch_one(
            State, "SELECT state FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s", {"id": task_id}
        )
    assert found is not None
    return found.state


def open_seal_tasks(shop: Shop) -> int:
    with shop.store.transaction(shop.tenant) as tx:
        found = tx.fetch_all(
            State,
            "SELECT state FROM fcon.task WHERE tenant_id = %(tenant_id)s AND kind = 'seal' AND state = 'queued'",
        )
    return len(found)


# -- full events ------------------------------------------------------------------------------------------


def test_a_full_event_is_sealed_into_a_version(shop: Shop):
    shop.push_and_seal("orders", an_order("evt-1", "paid"))

    assert sealed_records(shop) == [("paid", False)]


def test_a_sealed_event_is_done_with_its_version(shop: Shop):
    shop.push_and_seal("orders", an_order("evt-1", "paid"))

    [row] = events(shop)
    assert (row.state, row.has_version) == ("done", True)


def test_the_seal_task_ends_done(shop: Shop):
    task = shop.push_and_seal("orders", an_order("evt-1", "paid"))

    assert task_state(shop, task.id) == "done"


def test_a_deleted_record_is_sealed_as_a_delete(shop: Shop):
    shop.push_and_seal("orders", an_order("evt-1", "paid"))

    shop.push_and_seal("orders", Event("evt-2", record={"order_id": 1001}, is_deleted=True))

    assert sealed_records(shop) == [("paid", False), (None, True)]


def test_a_seal_with_no_event_to_claim_ends_done(shop: Shop):
    shop.push("orders", an_order("evt-1", "paid"))
    task = shop.claimed()
    with psycopg.connect(shop.database_url) as connection:  # its event waits for a later try
        connection.execute(
            "UPDATE fcon.inbox_event SET not_before = now() + interval '5 minutes' WHERE tenant_id = %(tenant_id)s",
            {"tenant_id": shop.tenant.tenant_id},
        )

    shop.sealed(task)

    assert (task_state(shop, task.id), sealed_records(shop)) == ("done", [])


def test_a_seal_whose_flow_was_switched_off_since_leaves_its_events_waiting(shop: Shop):
    shop.push("orders", an_order("evt-1", "paid"))
    with psycopg.connect(shop.database_url) as connection:  # the operator switched its flow off
        connection.execute(
            "UPDATE fcon.operator_setting SET value = 'off'"
            " WHERE tenant_id = %(tenant_id)s AND entry_id = %(flow)s AND setting = 'on'",
            {"tenant_id": shop.tenant.tenant_id, "flow": shop.entry("orders-copy")},
        )

    task = shop.sealed()

    assert (task_state(shop, task.id), events(shop)[0].state, sealed_records(shop)) == ("done", "waiting", [])


def _partition(shop: Shop, task: ClaimedTask) -> UUID:
    assert task.partition_id is not None
    return task.partition_id


def test_an_event_whose_record_fails_the_transforms_is_set_aside_with_its_reason(shop: Shop):
    shop.push_and_seal("orders", an_order("evt-1", "broken"))

    with shop.store.transaction(shop.tenant) as tx:
        set_aside = tx.fetch_all(
            SetAside,
            "SELECT key, reason_kind FROM fcon.set_aside_record WHERE tenant_id = %(tenant_id)s",
        )
    assert (events(shop)[0].state, set_aside) == ("set_aside", [SetAside("1001", "invalid")])


def test_an_event_whose_record_a_transform_gave_another_key_is_set_aside(shop: Shop):
    shop.push_and_seal("orders", an_order("evt-1", "rekeyed"))

    assert (events(shop)[0].state, sealed_records(shop)) == ("set_aside", [])


def test_an_event_whose_transform_skips_is_done_without_another_keys_version(shop: Shop):
    shop.push_and_seal(
        "orders", an_order("evt-1", "skipped"), Event("evt-2", record={"order_id": 1002, "status": "paid"})
    )

    assert [(each.event_id, each.state, each.has_version) for each in events(shop)] == [
        ("evt-1", "done", False),
        ("evt-2", "done", True),
    ]


def test_an_event_set_aside_keeps_no_mark(shop: Shop):
    shop.push_and_seal("orders", an_order("evt-1", "broken", sequence=1))

    shop.push_and_seal("orders", an_order("evt-2", "paid", sequence=1))

    assert sealed_records(shop) == [("paid", False)]


# -- a record's newest event kept (the owner's choice A) ---------------------------------------------------


def test_a_keys_newest_event_counts_whatever_order_it_came_in(shop: Shop):
    shop.push_and_seal("orders", an_order("evt-1", "shipped", sequence=2), an_order("evt-2", "paid", sequence=1))

    assert sealed_records(shop) == [("shipped", False)]


def test_an_older_event_arriving_in_a_later_batch_is_never_sealed(shop: Shop):
    shop.push_and_seal("orders", an_order("evt-1", "25.00", time=TEN_FIVE))

    shop.push_and_seal("orders", an_order("evt-2", "20.00", time=TEN))

    assert sealed_records(shop) == [("25.00", False)]


def test_an_older_event_is_done_counted_older_than_the_one_kept(shop: Shop):
    shop.push_and_seal("orders", an_order("evt-1", "shipped", sequence=2))

    shop.push_and_seal("orders", an_order("evt-2", "paid", sequence=1))

    older = events(shop)[1]
    assert (older.state, older.is_older_than_kept, older.has_version) == ("done", True, False)


def test_an_older_event_sealed_beside_a_new_one_gets_no_version(shop: Shop):
    shop.push_and_seal("orders", an_order("evt-1", "shipped", sequence=2))

    shop.push_and_seal(
        "orders", an_order("evt-2", "paid", sequence=1), Event("evt-3", record={"order_id": 1002, "status": "paid"})
    )

    assert [(row.event_id, row.has_version) for row in events(shop)[1:]] == [("evt-2", False), ("evt-3", True)]


def test_an_event_superseded_in_its_own_claim_gets_no_version(shop: Shop):
    shop.push_and_seal("orders", an_order("evt-1", "shipped", sequence=2), an_order("evt-2", "paid", sequence=1))

    assert [(row.event_id, row.has_version) for row in events(shop)] == [("evt-1", True), ("evt-2", False)]


def test_an_event_equal_to_the_one_kept_is_older(shop: Shop):
    shop.push_and_seal("orders", an_order("evt-1", "shipped", sequence=2))

    shop.push_and_seal("orders", an_order("evt-2", "paid", sequence=2))

    assert sealed_records(shop) == [("shipped", False)]


def test_an_event_without_marks_is_never_older(shop: Shop):
    shop.push_and_seal("orders", an_order("evt-1", "shipped", sequence=2))

    shop.push_and_seal("orders", an_order("evt-2", "paid"))

    assert sealed_records(shop) == [("shipped", False), ("paid", False)]


def test_an_event_with_unchanged_content_still_moves_the_mark(shop: Shop):
    shop.push_and_seal("orders", an_order("evt-1", "paid", sequence=1))
    shop.push_and_seal("orders", an_order("evt-2", "paid", sequence=3))  # no change: no version

    shop.push_and_seal("orders", an_order("evt-3", "shipped", sequence=2))

    assert sealed_records(shop) == [("paid", False)]


def test_trigger_events_keep_no_mark(shop: Shop):
    shop.holds({"1001": {"order_id": 1001, "status": "paid"}})
    shop.push_and_seal("fetched", Event("evt-1", key="1001", sequence=5))
    shop.holds({"1001": {"order_id": 1001, "status": "shipped"}})

    shop.push_and_seal("fetched", Event("evt-2", key="1001", sequence=1))

    assert sealed_records(shop, "fetched") == [("paid", False), ("shipped", False)]


# -- trigger events ------------------------------------------------------------------------------------------


def test_a_trigger_event_seals_the_record_fetched(shop: Shop):
    shop.holds({"1001": {"order_id": 1001, "status": "paid"}})

    shop.push_and_seal("fetched", Event("evt-1", key="1001"))

    assert sealed_records(shop, "fetched") == [("paid", False)]


def test_a_key_the_shop_no_longer_has_is_deleted(shop: Shop):
    shop.holds({"1001": {"order_id": 1001, "status": "paid"}})
    shop.push_and_seal("fetched", Event("evt-1", key="1001"))
    shop.holds({})

    shop.push_and_seal("fetched", Event("evt-2", key="1001"))

    assert sealed_records(shop, "fetched") == [("paid", False), (None, True)]


def test_an_event_whose_fetch_failed_waits_tried_once(shop: Shop):
    shop.holds(None)

    shop.push_and_seal("fetched", Event("evt-1", key="1001"))

    assert events(shop, "fetched") == [EventRow("evt-1", "waiting", 1, False, False)]


def test_a_fetch_past_the_datasets_fetch_time_limit_is_stopped_its_events_tried_once(shop: Shop):
    shop.set_setting(shop.tenant, shop.entry("fetched"), "fetch-time-limit", "1s")
    shop.holds({"1001": {"order_id": 1001, "status": "paid"}})
    shop.hangs()

    task = shop.push_and_seal("fetched", Event("evt-1", key="1001"))

    assert (task_state(shop, task.id), events(shop, "fetched"), sealed_records(shop, "fetched")) == (
        "done",
        [EventRow("evt-1", "waiting", 1, False, False)],
        [],
    )


@dataclass(frozen=True)
class Wait:
    wait: timedelta


def tried_before(shop: Shop, tries: int) -> None:
    """The tenant's waiting events have failed `tries` times already."""
    with psycopg.connect(shop.database_url) as connection:
        connection.execute(
            "UPDATE fcon.inbox_event SET tries = %(tries)s WHERE tenant_id = %(tenant_id)s AND state = 'waiting'",
            {"tenant_id": shop.tenant.tenant_id, "tries": tries},
        )


def event_wait(shop: Shop) -> timedelta:
    """How long the tenant's one event waits before it may be claimed again."""
    with shop.store.transaction(shop.tenant) as tx:
        found = tx.fetch_one(
            Wait,
            "SELECT not_before - statement_timestamp() AS wait FROM fcon.inbox_event WHERE tenant_id = %(tenant_id)s",
        )
    assert found is not None
    return found.wait


def waited_about(wait: timedelta, expected: timedelta) -> bool:
    """Whether a wait read a moment after it was set is the one expected."""
    return expected - timedelta(seconds=20) < wait <= expected


@pytest.mark.parametrize("tries", range(len(RETRY_WAITS)))
def test_a_failed_fetch_waits_the_schedules_wait_for_its_try(shop: Shop, tries: int):
    shop.holds(None)
    shop.push("fetched", Event("evt-1", key="1001"))
    tried_before(shop, tries)

    shop.sealed()

    assert waited_about(event_wait(shop), RETRY_WAITS[tries])


def test_a_failed_fetch_waits_at_most_an_hour(shop: Shop):
    """The owner, 18-Dec-2026: the growing wait is capped at 1 hour."""
    shop.holds(None)
    shop.push("fetched", Event("evt-1", key="1001"))
    tried_before(shop, 20)

    shop.sealed()

    assert waited_about(event_wait(shop), timedelta(hours=1))


def test_a_seal_failing_for_now_waits_the_sources_own_wait_when_longer(shop: Shop, monkeypatch: pytest.MonkeyPatch):
    def source_asking_two_hours(*args: object) -> ReadEnding:
        """The source is rate-limited: `fc.Retry(after=timedelta(hours=2))`."""
        return ReadEnding("passing", reason="rate-limited", retry_after=timedelta(hours=2))

    monkeypatch.setattr("fcon_server.hosting.session.run_read", source_asking_two_hours)

    shop.push_and_seal("orders", an_order("evt-1", "paid"))

    assert waited_about(event_wait(shop), timedelta(hours=2))


def test_a_failed_fetch_keeps_waiting_past_the_datasets_fetch_tries(shop: Shop):
    """The owner, 18-Dec-2026: a temporary failure is bounded by `retry-for`, not by `fetch-tries`."""
    shop.holds(None)
    shop.push("fetched", Event("evt-1", key="1001"))
    tried_before(shop, 20)

    shop.sealed()

    assert events(shop, "fetched")[0].state == "waiting"


def test_a_seal_leaving_events_waiting_adds_the_slices_next_seal_task(shop: Shop):
    shop.holds(None)

    shop.push_and_seal("fetched", Event("evt-1", key="1001"))

    assert open_seal_tasks(shop) == 1


@dataclass(frozen=True)
class SetAside:
    key: str
    reason_kind: str


def set_aside_keys(shop: Shop) -> list[SetAside]:
    with shop.store.transaction(shop.tenant) as tx:
        return tx.fetch_all(
            SetAside, "SELECT key, reason_kind FROM fcon.set_aside_record WHERE tenant_id = %(tenant_id)s ORDER BY key"
        )


def test_an_event_is_set_aside_as_fetch_failed_once_the_datasets_retry_for_has_passed(shop: Shop):
    shop.set_setting(shop.tenant, shop.entry("fetched"), "retry-for", "0s")
    shop.holds(None)

    shop.push_and_seal("fetched", Event("evt-1", key="1001"))

    with shop.store.transaction(shop.tenant) as tx:
        set_aside = tx.fetch_all(
            SetAside,
            "SELECT key, reason_kind FROM fcon.set_aside_record WHERE tenant_id = %(tenant_id)s",
        )
    assert (events(shop, "fetched")[0].state, set_aside) == ("set_aside", [SetAside("1001", "fetch_failed")])


def test_a_fetch_set_aside_once_its_retry_for_has_passed_gives_the_last_reason(shop: Shop):
    shop.set_setting(shop.tenant, shop.entry("fetched"), "retry-for", "0s")
    shop.holds({"1001": "busy"})  # type: ignore[dict-item]  # a word in place of a record names a failure

    shop.push_and_seal("fetched", Event("evt-1", key="1001"))

    assert set_aside_reasons(shop) == [
        Reason("fetch_failed", "the record could not be fetched for 0s: the shop's system is busy")
    ]


def fetched_in_batches_of_one(shop: Shop, holds: dict[str, object]) -> None:
    """Orders 1001 and 1002 fetched one per batch, from a shop's system holding these."""
    shop.set_setting(shop.tenant, shop.entry("fetched"), "fetch-batch-size", "1")
    shop.holds(holds)  # type: ignore[arg-type]  # a word in place of a record names a failure
    shop.push_and_seal("fetched", Event("evt-1", key="1001"), Event("evt-2", key="1002"))


def test_a_fetch_failing_for_good_sets_its_batchs_keys_aside_at_once(shop: Shop):
    """The owner, 18-Dec-2026: `fc.Fail` in a fetch is never tried again."""
    fetched_in_batches_of_one(shop, {"1001": "archived", "1002": {"order_id": 1002, "status": "paid"}})

    assert (events(shop, "fetched")[0], set_aside_keys(shop)) == (
        EventRow("evt-1", "set_aside", 1, False, False),
        [SetAside("1001", "fetch_failed")],
    )


def test_a_fetch_failing_for_good_leaves_the_other_batches_keys_sealed(shop: Shop):
    fetched_in_batches_of_one(shop, {"1001": "archived", "1002": {"order_id": 1002, "status": "paid"}})

    assert (events(shop, "fetched")[1].state, sealed_records(shop, "fetched")) == ("done", [("paid", False)])


def test_a_fetch_failing_for_good_is_set_aside_saying_so_with_its_reason(shop: Shop):
    fetched_in_batches_of_one(shop, {"1001": "archived", "1002": {"order_id": 1002, "status": "paid"}})

    assert set_aside_reasons(shop) == [
        Reason("fetch_failed", "the record could not be fetched, it failed for good: the order is archived")
    ]


def test_a_fetch_failing_with_a_programming_error_sets_its_batchs_keys_aside_at_once(shop: Shop):
    fetched_in_batches_of_one(shop, {"1001": "bug", "1002": {"order_id": 1002, "status": "paid"}})

    assert ([row.state for row in events(shop, "fetched")], set_aside_keys(shop)) == (
        ["set_aside", "done"],
        [SetAside("1001", "fetch_failed")],
    )


def test_a_fetch_asking_to_retry_after_a_wait_waits_it_when_longer_than_the_schedules(shop: Shop):
    shop.holds({"1001": "busy-2h"})  # type: ignore[dict-item]  # a word in place of a record names a failure

    shop.push_and_seal("fetched", Event("evt-1", key="1001"))

    assert waited_about(event_wait(shop), timedelta(hours=2))


def test_a_fetch_asking_to_retry_without_a_wait_waits_the_schedules(shop: Shop):
    shop.holds({"1001": "busy"})  # type: ignore[dict-item]  # a word in place of a record names a failure

    shop.push_and_seal("fetched", Event("evt-1", key="1001"))

    assert (events(shop, "fetched")[0].state, waited_about(event_wait(shop), RETRY_WAITS[0])) == ("waiting", True)


def test_a_fetch_asking_to_retry_waits_only_its_own_batchs_keys_longer(shop: Shop):
    fetched_in_batches_of_one(shop, {"1001": "busy-2h", "1002": "busy"})

    assert [
        waited_about(each, wait)
        for each, wait in zip(event_waits(shop), (timedelta(hours=2), RETRY_WAITS[0]), strict=True)
    ] == [True, True]


def event_waits(shop: Shop) -> list[timedelta]:
    """How long each of the tenant's events waits before it may be claimed again, by event id."""
    with shop.store.transaction(shop.tenant) as tx:
        found = tx.fetch_all(
            Wait,
            "SELECT not_before - statement_timestamp() AS wait FROM fcon.inbox_event WHERE tenant_id = %(tenant_id)s"
            " ORDER BY event_id",
        )
    return [each.wait for each in found]


# -- claims, crashes and tenants ----------------------------------------------------------------------------


def test_a_lost_claim_of_its_events_rolls_the_seal_back(shop: Shop, monkeypatch: pytest.MonkeyPatch):
    shop.push("orders", an_order("evt-1", "paid"))
    task = shop.claimed()

    def taken_meanwhile(tx: Transaction, partition_id: UUID, token: UUID, count: int) -> bool:
        """Another seal took the events once their claim expired, just before this one seals."""
        with psycopg.connect(shop.database_url) as connection:
            connection.execute(
                "UPDATE fcon.inbox_event SET event_claim_token = gen_random_uuid() WHERE tenant_id = %(tenant_id)s",
                {"tenant_id": shop.tenant.tenant_id},
            )
        return still_held(tx, partition_id, token, count)

    monkeypatch.setattr("fcon_server.worker.event_seals.still_held", taken_meanwhile)

    with pytest.raises(LeaseLostError):
        shop.sealed(task)

    assert (task_state(shop, task.id), sealed_records(shop), events(shop)[0].state) == ("claimed", [], "waiting")


@dataclass(frozen=True)
class VersionState:
    state: str


_VERSIONS = """
    SELECT state FROM fcon.version WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s
    ORDER BY created_at, id
"""


def version_states(shop: Shop, dataset: str) -> list[str]:
    with shop.store.transaction(shop.tenant) as tx:
        return [row.state for row in tx.fetch_all(VersionState, _VERSIONS, {"dataset_id": shop.entry(dataset)})]


@dataclass(frozen=True)
class VersionWay:
    way: str


@pytest.mark.parametrize(("dataset", "way"), [("fetched", "fetch"), ("orders", "read")], ids=["fetch", "no-fetch"])
def test_an_event_seal_takes_its_slice_by_the_way_fetch_only_where_its_dataset_fetches(
    shop: Shop, dataset: str, way: str
):
    shop.holds({"1001": {"order_id": 1001, "status": "paid"}})
    shop.push(dataset, Event("evt-1", key="1001") if dataset == "fetched" else an_order("evt-1", "paid"))

    shop.sealed()

    with shop.store.transaction(shop.tenant) as tx:
        found = tx.fetch_all(
            VersionWay,
            "SELECT way FROM fcon.version WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s",
            {"dataset_id": shop.entry(dataset)},
        )
    assert found == [VersionWay(way)]


def test_a_host_crashing_mid_fetch_leaves_its_events_waiting_and_the_task_tried_again(shop: Shop):
    shop.crashes()
    shop.push("fetched", Event("evt-1", key="1001"))

    task = shop.sealed()

    assert (task_state(shop, task.id), events(shop, "fetched")[0].state) == ("queued", "waiting")


@dataclass(frozen=True)
class Tried:
    outcome: str
    error_message: str | None
    tries_spent: int


def over_its_time_limit(*args: object) -> ReadEnding:
    """A read whose host was stopped at the seal's time limit, as when a transform never ends."""
    return ReadEnding("crashed", crash=Crash("time_limit", caused_by_task=True))


def test_a_seal_whose_host_is_stopped_at_the_time_limit_spends_a_try_saying_so(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
):
    """Issue 179: it ends as a read does, but is not told of the reads' own setting, which it does not have."""
    monkeypatch.setattr("fcon_server.hosting.session.run_read", over_its_time_limit)

    task = shop.push_and_seal("orders", an_order("evt-1", "paid"))

    with shop.store.transaction(shop.tenant) as tx:
        found = tx.fetch_one(
            Tried,
            "SELECT a.outcome, a.error_message, t.tries_spent FROM fcon.task t"
            " JOIN fcon.task_attempt a ON a.tenant_id = %(tenant_id)s AND a.task_id = t.id"
            " WHERE t.tenant_id = %(tenant_id)s AND t.id = %(id)s",
            {"id": task.id},
        )
    assert found == Tried("retried", "over its time limit", 1)
    assert (task_state(shop, task.id), events(shop)[0].state) == ("queued", "waiting")


def test_a_host_crashing_leaves_the_task_waiting_out_the_engines_retry_wait(shop: Shop):
    shop.crashes()
    shop.push("fetched", Event("evt-1", key="1001"))

    task = shop.sealed()

    with shop.store.transaction(shop.tenant) as tx:
        found = tx.fetch_one(
            Wait,
            "SELECT not_before - statement_timestamp() AS wait FROM fcon.task"
            " WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": task.id},
        )
    assert found is not None
    assert found.wait > timedelta(seconds=20)


def test_a_new_event_leaves_a_crashed_seal_waiting_out_the_engines_retry_wait(shop: Shop):
    """Adversarial G1: storing an event brings a queued seal forward, but not one waiting out a retry."""
    shop.crashes()
    shop.push("fetched", Event("evt-1", key="1001"))
    task = shop.sealed()

    with shop.store.transaction(shop.tenant) as tx:
        store_events(tx, pushed_dataset(tx, f"{shop.package}.fetched"), [Event("evt-2", key="1002")])
        found = tx.fetch_one(
            Wait,
            "SELECT not_before - statement_timestamp() AS wait FROM fcon.task"
            " WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": task.id},
        )
    assert found is not None
    assert found.wait > timedelta(seconds=20)


def test_an_event_whose_host_crashes_is_set_aside_as_invalid_after_the_datasets_fetch_tries(shop: Shop):
    """Adversarial H2: else the slice's replacement seal tasks crash on it for ever, each with a fresh crash budget."""
    shop.set_setting(shop.tenant, shop.entry("fetched"), "fetch-tries", "1")
    shop.crashes()

    shop.push_and_seal("fetched", Event("evt-1", key="1001"))

    with shop.store.transaction(shop.tenant) as tx:
        found = tx.fetch_one(
            Reason, "SELECT reason_kind, reason FROM fcon.set_aside_record WHERE tenant_id = %(tenant_id)s"
        )
    assert found is not None
    assert (events(shop, "fetched")[0].state, found.reason_kind, "the package host crashed" in found.reason) == (
        "set_aside",
        "invalid",
        True,
    )


def failing_for_now(*args: object) -> ReadEnding:
    """A read the host ends passing: the package could not go on, for now, by a fault of the task."""
    return ReadEnding("passing", reason="the record has a field the product keeps for itself")


def test_a_crash_is_never_set_aside_for_its_retry_for_before_its_fetch_tries(shop: Shop):
    shop.set_setting(shop.tenant, shop.entry("fetched"), "retry-for", "0s")
    shop.crashes()

    shop.push_and_seal("fetched", Event("evt-1", key="1001"))

    assert events(shop, "fetched")[0].state == "waiting"


def test_a_seal_failing_for_now_keeps_waiting_past_the_datasets_fetch_tries(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
):
    shop.set_setting(shop.tenant, shop.entry("orders"), "fetch-tries", "1")
    monkeypatch.setattr("fcon_server.hosting.session.run_read", failing_for_now)

    shop.push_and_seal("orders", an_order("evt-1", "paid"))

    assert events(shop)[0].state == "waiting"


def test_an_event_whose_seal_keeps_failing_for_now_is_set_aside_once_its_retry_for_has_passed(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
):
    """Adversarial I1: else the slice's replacement seal tasks fail on it for ever, each with a fresh retry budget."""
    shop.set_setting(shop.tenant, shop.entry("orders"), "retry-for", "0s")
    monkeypatch.setattr("fcon_server.hosting.session.run_read", failing_for_now)

    shop.push_and_seal("orders", an_order("evt-1", "paid"))

    with shop.store.transaction(shop.tenant) as tx:
        found = tx.fetch_one(
            Reason, "SELECT reason_kind, reason FROM fcon.set_aside_record WHERE tenant_id = %(tenant_id)s"
        )
    assert found is not None
    assert (events(shop)[0].state, found.reason_kind, "the product keeps for itself" in found.reason) == (
        "set_aside",
        "invalid",
        True,
    )


def waiting_for_another_read(*args: object) -> ReadEnding:
    """A read that waits for another read holding a slice: no failure."""
    return ReadEnding("passing", reason="another read holds a slice of the dataset", spends_try=False)


def test_a_seal_waiting_for_another_read_gives_its_events_back_untried(shop: Shop, monkeypatch: pytest.MonkeyPatch):
    shop.set_setting(shop.tenant, shop.entry("orders"), "fetch-tries", "1")
    monkeypatch.setattr("fcon_server.hosting.session.run_read", waiting_for_another_read)

    shop.push_and_seal("orders", an_order("evt-1", "paid"))

    assert [(row.state, row.tries) for row in events(shop)] == [("waiting", 0)]


def cancelled(*args: object) -> ReadEnding:
    """A read whose task was cancelled meanwhile."""
    return ReadEnding("cancelled")


def test_a_cancelled_seal_gives_its_events_back_untried(shop: Shop, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("fcon_server.hosting.session.run_read", cancelled)

    shop.push_and_seal("orders", an_order("evt-1", "paid"))

    assert [(row.state, row.tries) for row in events(shop)] == [("waiting", 0)]


def test_a_crashed_seals_events_wait_the_schedules_first_wait(shop: Shop):
    """The owner, 18-Dec-2026: a crash is temporary."""
    shop.crashes()

    shop.push_and_seal("fetched", Event("evt-1", key="1001"))

    assert waited_about(event_wait(shop), RETRY_WAITS[0])


def test_a_host_crashing_while_its_slices_next_seal_is_queued_ends_the_task_for_it(shop: Shop):
    """Review F10: queued again, it would be a second open seal of its slice; the next one takes its events."""
    shop.crashes()
    shop.push("fetched", Event("evt-1", key="1001"))
    task = shop.claimed()
    shop.push_only("fetched", Event("evt-2", key="1002"))  # its slice's next seal task is queued

    shop.sealed(task)

    assert (task_state(shop, task.id), [row.state for row in events(shop, "fetched")]) == (
        "cancelled",
        ["waiting", "waiting"],
    )


def test_a_host_crashing_while_only_a_comparisons_seal_of_its_slice_is_queued_is_tried_again(shop: Shop):
    """A comparison's seal never takes an event seal's events (newest-version-wins, design decision 5)."""
    shop.crashes()
    shop.push("fetched", Event("evt-1", key="1001"))
    task = shop.claimed()
    with shop.store.transaction(shop.tenant) as tx:  # the comparison's seal of the slice
        run_id = add_run(tx, NewRun(task.flow_id, "backfill"))
        add_task(tx, NewTask("seal", task.flow_id, "1.0", run_id=run_id, partition_id=task.partition_id))

    shop.sealed(task)

    assert task_state(shop, task.id) == "queued"


def test_a_reclaimed_task_cleans_up_its_earlier_read_and_takes_its_events_again(shop: Shop):
    shop.holds({"1001": {"order_id": 1001, "status": "paid"}})
    shop.push("fetched", Event("evt-1", key="1001"))
    task = shop.claimed()
    with shop.store.transaction(shop.tenant) as tx:
        partition = partition_of(tx, task)
        claim_events(tx, _partition(shop, task), new_id(), timedelta(minutes=5))  # its worker died mid-fetch
    dataset = dataset_of(partition.dataset_id, partition.definition, partition.package_version_id)
    read = start_read(shop.store, shop.tenant, dataset, read_id=task.id)
    read.add_block([{"order_id": 1001, "status": "half"}])
    shop.ready_now()  # their claim has expired

    shop.sealed(task)

    assert (version_states(shop, "fetched"), sealed_records(shop, "fetched")) == (
        ["cleaned_up", "sealed"],
        [("paid", False)],
    )


@dataclass(frozen=True)
class _SliceKey:
    partition_id: UUID
    key: str


def test_a_claim_cut_short_by_a_budget_takes_the_earliest_stored_events_first(shop: Shop):
    """Adversarial round 6, L1-3: by key first, a key sorting late waits for ever while earlier keys keep coming."""
    for order_id in range(9020, 9000, -1):  # stored highest key first, each in a push of its own
        shop.push("orders", Event(f"evt-{order_id}", record={"order_id": order_id, "status": "paid"}))
    with shop.store.transaction(shop.tenant) as tx:
        stored = tx.fetch_all(
            _SliceKey,
            "SELECT partition_id, key FROM fcon.inbox_event WHERE tenant_id = %(tenant_id)s ORDER BY created_at",
            {},
        )
    by_slice: dict[UUID, list[str]] = {}
    for each in stored:
        by_slice.setdefault(each.partition_id, []).append(each.key)
    slice_id, keys = next((slice_id, keys) for slice_id, keys in by_slice.items() if len(keys) > 1)

    with shop.store.transaction(shop.tenant) as tx:
        claimed = claim_events(tx, slice_id, new_id(), timedelta(minutes=5), most=1)

    assert [each.key for each in claimed] == [keys[0]]  # the first stored, though its key sorts last


def test_a_reclaimed_task_takes_back_the_events_its_earlier_attempt_claimed(
    shop: Shop, force_task: Callable[..., None]
):
    shop.push("orders", an_order("evt-1", "paid"))
    earlier = shop.claimed()
    with shop.store.transaction(shop.tenant) as tx:
        claim_events(tx, _partition(shop, earlier), earlier.claim_token, timedelta(minutes=5))  # then its worker died
    shop.push_only("orders", an_order("evt-2", "shipped"))
    again = replace(earlier, claim_token=new_id())
    force_task(shop.tenant, again.id, claim_token=again.claim_token)  # the sweeper returned it, a worker claimed it

    shop.sealed(again)

    assert [row.state for row in events(shop)] == ["done", "waiting"]  # one at a time once a seal was lost (#258)
    shop.sealed(shop.claimed())  # the slice's next seal
    assert [row.state for row in events(shop)] == ["done", "done"]
    assert ("shipped", False) in sealed_records(shop)


def test_an_event_whose_seal_was_lost_three_times_is_set_aside_and_the_others_go_on(
    shop: Shop, force_task: Callable[..., None]
):
    shop.push("orders", an_order("evt-1", "paid"))
    task = shop.claimed()
    for _ in range(3):  # each seal takes the last one's claim back, then its own worker dies
        token = new_id()
        with shop.store.transaction(shop.tenant) as tx:
            release_earlier_claims(tx, _partition(shop, task), token)
            claim_events(tx, _partition(shop, task), token, timedelta(minutes=5))
    shop.push_only("orders", Event("evt-2", record={"order_id": 1002, "status": "paid"}))
    again = replace(task, claim_token=new_id())
    force_task(shop.tenant, again.id, claim_token=again.claim_token)

    shop.sealed(again)  # its third lost seal: set aside; the one left goes

    with shop.store.transaction(shop.tenant) as tx:
        found = tx.fetch_all(
            Reason, "SELECT reason_kind, reason FROM fcon.set_aside_record WHERE tenant_id = %(tenant_id)s"
        )
    assert [row.state for row in events(shop)] == ["set_aside", "done"]
    assert found == [Reason(FETCH_FAILED, SEAL_LOST)]


def test_a_claim_cut_short_takes_a_keys_events_in_the_order_stored(shop: Shop, monkeypatch: pytest.MonkeyPatch):
    """Review F3: the numbered event stored second never goes before the unnumbered one stored first."""
    shop.push("orders", an_order("evt-1", "paid"))
    shop.push_only("orders", an_order("evt-2", "shipped", sequence=1))
    task = shop.claimed()
    monkeypatch.setattr("fcon_server.events.claims.SEAL_AT", 1)

    with shop.store.transaction(shop.tenant) as tx:
        (taken,) = claim_events(tx, _partition(shop, task), new_id(), timedelta(minutes=5))

    assert taken.sequence is None


def test_two_seals_of_a_slice_never_claim_the_same_event(shop: Shop):
    shop.push("orders", an_order("evt-1", "paid"), Event("evt-2", record={"order_id": 1002, "status": "paid"}))
    task = shop.claimed()
    partition_id = _partition(shop, task)

    with shop.store.transaction(shop.tenant) as first, shop.store.transaction(shop.tenant) as second:
        taken_first = claim_events(first, partition_id, new_id(), timedelta(minutes=5))
        taken_second = claim_events(second, partition_id, new_id(), timedelta(minutes=5))

    assert not {each.id for each in taken_first} & {each.id for each in taken_second}


def test_a_second_seal_of_a_slice_waits_for_the_one_running(shop: Shop, monkeypatch: pytest.MonkeyPatch):
    shop.push("orders", an_order("evt-1", "paid", sequence=1))
    first = shop.claimed()
    hosted = session.run_read

    def overtaken(*args: object) -> ReadEnding:
        """While the first seal's host runs, a newer event arrives and a second seal of the slice runs."""
        shop.push_only("orders", an_order("evt-2", "shipped", sequence=2))
        with monkeypatch.context() as unpatched:
            unpatched.setattr("fcon_server.hosting.session.run_read", hosted)
            shop.sealed()
        return hosted(*args)  # type: ignore[arg-type]

    monkeypatch.setattr("fcon_server.hosting.session.run_read", overtaken)
    shop.sealed(first)
    monkeypatch.setattr("fcon_server.hosting.session.run_read", hosted)
    shop.ready_now()

    shop.sealed()

    assert sealed_records(shop) == [("paid", False), ("shipped", False)]


def test_a_keys_mark_never_moves_back(shop: Shop):
    dataset_id = shop.entry("orders")
    with shop.store.transaction(shop.tenant) as tx:
        keep_newest(tx, dataset_id, [a_claimed_event(sequence=2)])
        keep_newest(tx, dataset_id, [a_claimed_event(sequence=1)])

        assert kept_marks(tx, dataset_id, ["1001"]) == {"1001": EventMark(2, None)}


def a_claimed_event(sequence: int) -> ClaimedEvent:
    return ClaimedEvent(new_id(), TEN, "full", "1001", sequence, None, None, False, 0)


@dataclass(frozen=True)
class Count:
    count: int


def test_events_beyond_what_one_frame_carries_are_left_for_the_next_seal(shop: Shop):
    long_keys = [Event(f"evt-{n}", record={"order_id": f"{n:0200d}", "status": "paid"}) for n in range(1_000)]
    shop.push("orders", *long_keys)  # some 250 a slice: more keys than one frame's header carries
    task = shop.claimed()
    with shop.store.transaction(shop.tenant) as tx:
        waiting = tx.fetch_one(
            Count,
            "SELECT count(*) AS count FROM fcon.inbox_event WHERE tenant_id = %(tenant_id)s AND partition_id = %(id)s",
            {"id": _partition(shop, task)},
        )

        taken = claim_events(tx, _partition(shop, task), new_id(), timedelta(minutes=5))

    assert waiting is not None
    assert (len(taken) < waiting.count, claimed_events(shop).count(True)) == (True, len(taken))


@dataclass(frozen=True)
class Expiry:
    expires_in: timedelta


def test_a_seals_claim_on_its_events_lasts_as_long_as_the_seal_may(shop: Shop, monkeypatch: pytest.MonkeyPatch):
    shop.push("orders", an_order("evt-1", "paid"))
    hosted = session.run_read
    seen: list[timedelta] = []

    def watched(*args: object) -> ReadEnding:
        with shop.store.transaction(shop.tenant) as tx:
            found = tx.fetch_one(
                Expiry,
                "SELECT claim_expires_at - statement_timestamp() AS expires_in FROM fcon.inbox_event"
                " WHERE tenant_id = %(tenant_id)s",
            )
        assert found is not None
        seen.append(found.expires_in)
        return hosted(*args)  # type: ignore[arg-type]

    monkeypatch.setattr("fcon_server.hosting.session.run_read", watched)

    shop.sealed()

    assert seen[0] > timedelta(seconds=SEAL_TIME_LIMIT_S)


def test_another_tenants_seal_never_claims_a_tenants_events(shop: Shop, new_tenant: Callable[[], Context]):
    shop.push("orders", an_order("evt-1", "paid"))
    task = shop.claimed()

    with shop.store.transaction(new_tenant()) as tx:
        taken = claim_events(tx, _partition(shop, task), new_id(), timedelta(minutes=5))

    assert taken == []


def test_no_log_line_holds_a_key_or_a_record(shop: Shop, caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.DEBUG)
    shop.holds(None)

    shop.push_and_seal("fetched", Event("evt-1", key="98765"))
    shop.push_and_seal("orders", Event("evt-2", record={"order_id": 98766, "status": "secret-status"}))

    assert ("98765" not in caplog.text, "98766" not in caplog.text, "secret-status" not in caplog.text) == (
        True,
        True,
        True,
    )


def test_no_log_line_holds_a_set_aside_events_key_or_reason(shop: Shop, caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.DEBUG)

    shop.push_and_seal("orders", Event("evt-1", record={"order_id": 98767, "status": "broken"}))

    assert ("98767" not in caplog.text, "the status is broken" not in caplog.text) == (True, True)


def test_a_seals_log_line_names_its_tenant(shop: Shop, caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.INFO, logger="fcon.worker")

    shop.push_and_seal("orders", an_order("evt-1", "paid"))

    [line] = [record.getMessage() for record in caplog.records if record.getMessage().startswith("event seal task")]
    assert f"tenant {shop.tenant.tenant_id}" in line


def test_a_seal_leaving_no_event_waiting_adds_no_seal_task(shop: Shop):
    shop.push_and_seal("orders", an_order("evt-1", "paid"))

    assert open_seal_tasks(shop) == 0


def test_a_seal_whose_lease_is_lost_writes_nothing(shop: Shop, force_task: Callable[..., None]):
    shop.push("orders", an_order("evt-1", "paid"))
    task = shop.claimed()
    force_task(shop.tenant, task.id, claim_token=new_id())  # another worker claimed it since

    shop.sealed(task)

    assert (sealed_records(shop), events(shop)[0].state) == ([], "waiting")


def test_an_error_talking_to_the_host_stops_it_and_cleans_up_the_read(shop: Shop, monkeypatch: pytest.MonkeyPatch):
    shop.push("orders", an_order("evt-1", "paid"))
    task = shop.claimed()

    def failing(*args: object) -> ReadEnding:
        read = cast(Read, args[3])
        read.add_block([{"order_id": 1001, "status": "half"}])
        raise StoreError("the database went away")

    monkeypatch.setattr("fcon_server.hosting.session.run_read", failing)

    with pytest.raises(StoreError):
        shop.sealed(task)

    assert (shop.host.process.stopped_for, version_states(shop, "orders")) == ("protocol", ["cleaned_up"])


def test_an_error_talking_to_the_host_after_the_lease_was_lost_cleans_up_nothing(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, force_task: Callable[..., None]
):
    shop.push("orders", an_order("evt-1", "paid"))
    task = shop.claimed()

    def lost_then_failing(*args: object) -> ReadEnding:
        cast(Read, args[3]).add_block([{"order_id": 1001, "status": "half"}])
        force_task(shop.tenant, task.id, claim_token=new_id())  # another worker claimed it, and reads under its id
        raise StoreError("the database went away")

    monkeypatch.setattr("fcon_server.hosting.session.run_read", lost_then_failing)

    with pytest.raises(StoreError):
        shop.sealed(task)

    assert version_states(shop, "orders") == ["open"]


# -- a seal that fails for good never holds its slice -------------------------------------------------------


@dataclass(frozen=True)
class Claim:
    has_claim: bool


def claimed_events(shop: Shop) -> list[bool]:
    with shop.store.transaction(shop.tenant) as tx:
        rows = tx.fetch_all(
            Claim,
            "SELECT event_claim_token IS NOT NULL AS has_claim FROM fcon.inbox_event WHERE tenant_id = %(tenant_id)s",
        )
    return [row.has_claim for row in rows]


def failing_after_a_block(*args: object) -> ReadEnding:
    """A read that writes a block, then ends lasting: the package failed the read."""
    cast(Read, args[3]).add_block([{"order_id": 1001, "status": "half"}])
    return ReadEnding("lasting", reason="the package failed the read")


def test_a_seal_failed_for_good_cleans_up_its_read(shop: Shop, monkeypatch: pytest.MonkeyPatch):
    shop.push("orders", an_order("evt-1", "paid"))
    monkeypatch.setattr("fcon_server.hosting.session.run_read", failing_after_a_block)

    task = shop.sealed()

    assert (task_state(shop, task.id), version_states(shop, "orders"), claimed_events(shop)) == (
        "failed",
        ["cleaned_up"],
        [False],
    )


def test_a_seal_failed_for_good_sets_its_claimed_events_aside_at_once_with_its_reason(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
):
    """The owner, 18-Dec-2026: a permanent error (`fc.Fail`, a programming error) is never tried again."""
    monkeypatch.setattr("fcon_server.hosting.session.run_read", failing_after_a_block)

    shipped = Event("evt-2", record={"order_id": 1002, "status": "shipped"})
    shop.push_and_seal("orders", an_order("evt-1", "paid"), shipped)

    assert ([row.state for row in events(shop)], set_aside_reasons(shop)) == (
        ["set_aside", "set_aside"],
        [Reason("invalid", "the package failed the read"), Reason("invalid", "the package failed the read")],
    )


def test_after_a_seal_failed_for_good_a_new_event_of_its_slice_seals(shop: Shop, monkeypatch: pytest.MonkeyPatch):
    shop.push("orders", an_order("evt-1", "paid", sequence=1))
    with monkeypatch.context() as patched:
        patched.setattr("fcon_server.hosting.session.run_read", failing_after_a_block)
        shop.sealed()

    shop.push_and_seal("orders", an_order("evt-2", "shipped", sequence=2))

    assert sealed_records(shop) == [("shipped", False)]


def a_misfit_failing_its_version(shop: Shop) -> ClaimedTask:
    """A seal of the strict dataset, whose misfit fails the version: order 1002's status is not text."""
    shop.set_setting(shop.tenant, shop.entry("strict-copy"), "on", "on")
    paid = Event("evt-1", record={"order_id": 1001, "status": "paid"})
    return shop.push_and_seal("strict", paid, Event("evt-2", record={"order_id": 1002, "status": 5}))


def test_a_misfit_failing_its_version_sets_its_keys_events_aside_at_once(shop: Shop):
    a_misfit_failing_its_version(shop)

    assert ([(row.event_id, row.state, row.tries) for row in events(shop, "strict")], set_aside_keys(shop)) == (
        [("evt-1", "waiting", 0), ("evt-2", "set_aside", 1)],
        [SetAside("1002", "invalid")],
    )


def test_a_misfit_failing_its_version_is_set_aside_with_the_shape_checks_reason(shop: Shop):
    a_misfit_failing_its_version(shop)

    [found] = set_aside_reasons(shop)
    assert "the shape check failed" in found.reason


def test_a_misfit_failing_its_version_leaves_the_other_keys_events_to_the_next_seal(shop: Shop):
    a_misfit_failing_its_version(shop)
    shop.ready_now()

    shop.sealed()

    assert [(row.event_id, row.state) for row in events(shop, "strict")] == [("evt-1", "done"), ("evt-2", "set_aside")]


def a_keys_event_delayed_by_a_failing_fetch(shop: Shop) -> None:
    """Order 1001's event waits a try: the shop's system is down."""
    shop.holds(None)
    shop.push_and_seal("fetched", Event("evt-1", key="1001"))


def test_a_keys_newer_event_to_fetch_is_sealed_while_an_earlier_one_of_its_key_waits_a_try(shop: Shop):
    """Newest-version-wins, decision 4: an event that only names its record holds back none; tickets order the answers."""
    a_keys_event_delayed_by_a_failing_fetch(shop)
    shop.holds({"1001": {"order_id": 1001, "status": "paid"}})
    shop.push_only("fetched", Event("evt-2", key="1001"))

    shop.sealed()

    assert [(row.event_id, row.state, row.tries) for row in events(shop, "fetched")] == [
        ("evt-1", "waiting", 1),
        ("evt-2", "done", 0),
    ]


def stored_before_fetch_came_in(shop: Shop, event_id: str) -> None:
    """The event becomes one stored with its record, as under a version that could not fetch: it waits its try still."""
    with psycopg.connect(shop.database_url) as connection:
        connection.execute(
            'UPDATE fcon.inbox_event SET kind = \'full\', payload = \'{"order_id": 1001, "status": "old"}\''
            " WHERE tenant_id = %(tenant_id)s AND event_id = %(event_id)s",
            {"tenant_id": shop.tenant.tenant_id, "event_id": event_id},
        )


def test_a_keys_newer_event_is_sealed_while_an_earlier_one_with_its_record_waits_a_try_where_the_dataset_fetches(
    shop: Shop,
):
    """Newest-version-wins, decision 4: where fetch is in force, every event is fetched, so none holds back another."""
    a_keys_event_delayed_by_a_failing_fetch(shop)
    stored_before_fetch_came_in(shop, "evt-1")
    shop.holds({"1001": {"order_id": 1001, "status": "paid"}})
    shop.push_only("fetched", Event("evt-2", key="1001"))

    shop.sealed()

    assert [(row.event_id, row.state) for row in events(shop, "fetched")] == [("evt-1", "waiting"), ("evt-2", "done")]


def test_the_next_wait_of_a_slice_that_fetches_waits_for_no_earlier_event_of_a_key(shop: Shop):
    a_keys_event_delayed_by_a_failing_fetch(shop)
    stored_before_fetch_came_in(shop, "evt-1")
    with shop.store.transaction(shop.tenant) as tx:
        store_events(tx, pushed_dataset(tx, f"{shop.package}.fetched"), [Event("evt-2", key="1001")])
        partition_id = tx.fetch_one(
            Id, "SELECT partition_id AS id FROM fcon.inbox_event WHERE tenant_id = %(tenant_id)s LIMIT 1"
        )
        assert partition_id is not None

        wait = next_wait(tx, partition_id.id, fetches=True)

    assert wait == timedelta(0)


def test_a_keys_newer_event_to_fetch_has_the_slices_next_seal_wait_for_no_earlier_try(shop: Shop):
    """Newest-version-wins, decision 4: the slice's seal starts as soon as the newer event may be claimed."""
    a_keys_event_delayed_by_a_failing_fetch(shop)

    with shop.store.transaction(shop.tenant) as tx:
        store_events(tx, pushed_dataset(tx, f"{shop.package}.fetched"), [Event("evt-2", key="1001")])
        found = tx.fetch_one(
            Wait,
            "SELECT not_before - statement_timestamp() AS wait FROM fcon.task"
            " WHERE tenant_id = %(tenant_id)s AND kind = 'seal' AND state = 'queued'",
        )
    assert found is not None
    assert found.wait < timedelta(seconds=20)


@dataclass(frozen=True)
class Reason:
    reason_kind: str
    reason: str


def set_aside_reasons(shop: Shop) -> list[Reason]:
    with shop.store.transaction(shop.tenant) as tx:
        return tx.fetch_all(
            Reason, "SELECT reason_kind, reason FROM fcon.set_aside_record WHERE tenant_id = %(tenant_id)s ORDER BY key"
        )


def test_a_read_left_open_by_a_failed_seal_task_is_cleaned_up_by_the_next_seal_of_its_slice(
    shop: Shop, force_task: Callable[..., None]
):
    shop.push("orders", an_order("evt-1", "paid"))
    failed = shop.claimed()
    with shop.store.transaction(shop.tenant) as tx:
        partition = partition_of(tx, failed)
        claim_events(tx, _partition(shop, failed), failed.claim_token, timedelta(minutes=5))
    dataset = dataset_of(partition.dataset_id, partition.definition, partition.package_version_id)
    start_read(shop.store, shop.tenant, dataset, read_id=failed.id).add_block([{"order_id": 1001, "status": "half"}])
    force_task(shop.tenant, failed.id, state="failed")  # its worker crashed for the third time

    shop.push_and_seal("orders", an_order("evt-2", "shipped"))

    assert (version_states(shop, "orders"), sealed_records(shop)) == (["cleaned_up", "sealed"], [("shipped", False)])


def test_a_read_left_open_by_a_cancelled_comparison_is_cleaned_up_by_the_next_seal_of_its_slice(
    shop: Shop, force_task: Callable[..., None], force_run: Callable[..., None]
):
    shop.push("orders", an_order("evt-1", "paid"))
    seal = shop.claimed()
    with shop.store.transaction(shop.tenant) as tx:
        partition = partition_of(tx, seal)
        run_id = add_run(tx, NewRun(flow_id=shop.entry("orders-copy"), started_by="backfill"))
        assert run_id is not None
        read_id = add_task(tx, NewTask("read", shop.entry("orders-copy"), "1.0", run_id, seal.partition_id))
    assert read_id is not None
    dataset = dataset_of(partition.dataset_id, partition.definition, partition.package_version_id)
    start_read(shop.store, shop.tenant, dataset, [cast(Values, partition.values)], read_id=read_id)  # read, unsealed
    force_task(shop.tenant, read_id, state="cancelled")
    force_run(shop.tenant, run_id, state="cancelled")

    shop.sealed(seal)

    assert (version_states(shop, "orders"), sealed_records(shop)) == (["cleaned_up", "sealed"], [("paid", False)])


def test_a_read_whose_seal_task_is_claimed_again_during_the_clean_up_is_left_to_it(
    shop: Shop, force_task: Callable[..., None]
):
    """Review F1: the clean-up waits for the claim, then sees the task runs again and leaves its read."""
    shop.push("orders", an_order("evt-1", "paid"))
    returned = shop.claimed()
    with shop.store.transaction(shop.tenant) as tx:
        partition = partition_of(tx, returned)
    dataset = dataset_of(partition.dataset_id, partition.definition, partition.package_version_id)
    start_read(shop.store, shop.tenant, dataset, read_id=returned.id).add_block([{"order_id": 1001, "status": "half"}])
    force_task(shop.tenant, returned.id, state="queued")  # the sweeper returned it
    with psycopg.connect(shop.database_url) as claiming:
        claiming.execute(  # a worker claims it again, not yet committed
            "UPDATE fcon.task SET state = 'claimed' WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"tenant_id": shop.tenant.tenant_id, "id": returned.id},
        )
        cleaning = threading.Thread(
            target=clean_up_seal_orphans, args=(shop.store, shop.tenant, _partition(shop, returned))
        )
        cleaning.start()
        cleaning.join(timeout=2)  # long enough for a clean-up that does not wait to end
    cleaning.join()

    assert version_states(shop, "orders") == ["open"]


def test_a_seal_given_up_mid_read_writes_nothing_more(shop: Shop, monkeypatch: pytest.MonkeyPatch):
    shop.push("orders", an_order("evt-1", "paid"))
    task = shop.claimed()
    monkeypatch.setattr("fcon_server.hosting.session.run_read", failing_after_a_block)
    given_up = RunningTask(task, default_settings())
    given_up.given_up.set()  # its lease's renewals failed, and its host was stopped

    run_event_seal(shop.store, shop.tenant, given_up, shop.host, shop.code, SEAL_TIME_LIMIT_S)

    assert (task_state(shop, task.id), version_states(shop, "orders"), claimed_events(shop)) == (
        "claimed",
        ["open"],
        [True],
    )


def test_a_seal_failing_after_its_lease_was_lost_writes_nothing_more(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, force_task: Callable[..., None]
):
    shop.push("orders", an_order("evt-1", "paid"))
    task = shop.claimed()

    def lost_then_failing(*args: object) -> ReadEnding:
        ending = failing_after_a_block(*args)
        force_task(shop.tenant, task.id, claim_token=new_id())  # another worker claimed it meanwhile
        return ending

    monkeypatch.setattr("fcon_server.hosting.session.run_read", lost_then_failing)

    shop.sealed(task)

    assert (version_states(shop, "orders"), claimed_events(shop)) == (["open"], [True])


# -- numbers stay exact decimals, never floats (owner, 18-Dec-2026) ----------------------------------------

EXACT = {"order_id": 1001, "total": Decimal("12.10"), "share": Decimal("0.30000000000000004")}


def test_an_events_numbers_are_claimed_back_from_the_inbox_as_exact_decimals(shop: Shop):
    shop.push("orders", Event("evt-1", record=EXACT))
    task = shop.claimed()

    with shop.store.transaction(shop.tenant) as tx:
        [claimed] = claim_events(tx, _partition(shop, task), new_id(), timedelta(minutes=5))

    assert claimed.payload == EXACT


def test_an_events_numbers_arrive_in_the_sealed_version_exactly_as_sent(shop: Shop):
    shop.push_and_seal("orders", Event("evt-1", record=EXACT))

    with shop.store.transaction(shop.tenant) as tx:
        blocks = tx.fetch_all(Data, _SEALED_RECORDS, {"dataset_id": shop.entry("orders")})
    [record] = [each.fields for block in blocks for each in decode_records(block.data)]
    assert (record["total"], record["share"]) == (Decimal("12.10"), Decimal("0.30000000000000004"))


def test_an_events_whole_number_past_64_bits_is_sealed_exactly(shop: Shop):
    shop.push_and_seal("orders", Event("evt-1", record={"order_id": 1001, "reference": 123456789012345678901}))

    with shop.store.transaction(shop.tenant) as tx:
        blocks = tx.fetch_all(Data, _SEALED_RECORDS, {"dataset_id": shop.entry("orders")})
    [record] = [each.fields for block in blocks for each in decode_records(block.data)]
    assert record["reference"] == 123456789012345678901


# -- a connection that gives the seal no token (oauth2-tokens, design decision 6) ---------------------------


def no_token(outcome: SignInFailed | WaitForSignIn, then: Callable[[], None] = lambda: None) -> Callable[..., object]:
    """The worker's connection values, as a connection that signs in gives them when it has no token: `outcome`."""

    def given(*_args: object) -> object:
        then()
        return outcome

    return given


def test_a_seal_whose_sign_in_failed_fails_giving_its_events_back_untried(shop: Shop, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("fcon_server.worker.event_seals.connection_values", no_token(SignInFailed("sign-in failed")))
    shop.push("orders", an_order("evt-1", "paid"))

    task = shop.sealed()

    assert (task_state(shop, task.id), events(shop)[0].state, events(shop)[0].tries) == ("failed", "waiting", 0)
    assert version_states(shop, "orders") == ["cleaned_up"]
    assert open_seal_tasks(shop) == 1  # the slice's next seal takes its events


def test_a_seal_waiting_for_its_sign_in_is_put_off_spending_no_try(shop: Shop, monkeypatch: pytest.MonkeyPatch):
    waiting = no_token(WaitForSignIn(timedelta(seconds=5)))
    monkeypatch.setattr("fcon_server.worker.event_seals.connection_values", waiting)
    shop.push("orders", an_order("evt-1", "paid"))

    task = shop.sealed()

    assert (task_state(shop, task.id), events(shop)[0].tries, open_seal_tasks(shop)) == ("queued", 0, 1)


def test_a_seal_whose_sign_in_failed_leaves_its_slices_next_seal_waiting_a_minute(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
):
    """Codex review: else the next seal takes the events back in 2 seconds and fails the same way, for ever."""
    monkeypatch.setattr("fcon_server.worker.event_seals.connection_values", no_token(SignInFailed("sign-in failed")))
    shop.push("orders", an_order("evt-1", "paid"))

    task = shop.sealed()

    with shop.store.transaction(shop.tenant) as tx:
        found = tx.fetch_one(
            Wait,
            "SELECT not_before - statement_timestamp() AS wait FROM fcon.task"
            " WHERE tenant_id = %(tenant_id)s AND kind = 'seal' AND id <> %(id)s AND state = 'queued'",
            {"id": task.id},
        )
    assert found is not None
    assert found.wait > timedelta(seconds=50)


def test_a_seal_waiting_for_its_sign_in_while_its_slices_next_seal_is_queued_is_cancelled_for_it(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
):
    """Codex review: queuing it again would break the slice's one open seal task, and roll back its ending."""
    monkeypatch.setattr(
        "fcon_server.worker.event_seals.connection_values", no_token(WaitForSignIn(timedelta(seconds=5)))
    )
    shop.push("orders", an_order("evt-1", "paid"))
    task = shop.claimed()
    shop.push_only("orders", an_order("evt-2", "paid"))  # its slice's next seal task is queued

    shop.sealed(task)

    assert (task_state(shop, task.id), open_seal_tasks(shop), [row.tries for row in events(shop)]) == (
        "cancelled",
        1,
        [0, 0],
    )


def test_a_seal_waiting_for_its_sign_in_hands_its_used_rerun_to_its_slices_next_seal(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, force_task: Callable[..., None]
):
    """Codex review round 2: else the next seal is turned down for free again, and the side never pauses."""
    monkeypatch.setattr(
        "fcon_server.worker.event_seals.connection_values", no_token(WaitForSignIn(timedelta(seconds=5)))
    )
    shop.push("orders", an_order("evt-1", "paid"))
    task = shop.claimed()
    force_task(shop.tenant, task.id, sign_in_rerun_used=True)
    shop.push_only("orders", an_order("evt-2", "paid"))

    shop.sealed(task)

    with shop.store.transaction(shop.tenant) as tx:
        found = tx.fetch_all(
            RerunUsed,
            "SELECT sign_in_rerun_used FROM fcon.task"
            " WHERE tenant_id = %(tenant_id)s AND kind = 'seal' AND state IN ('queued', 'waiting')",
        )
    assert found == [RerunUsed(sign_in_rerun_used=True)]


def test_a_seal_with_no_token_whose_lease_is_lost_writes_nothing(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, force_task: Callable[..., None]
):
    shop.push("orders", an_order("evt-1", "paid"))
    task = shop.claimed()
    lost = no_token(SignInFailed("sign-in failed"), lambda: force_task(shop.tenant, task.id, claim_token=new_id()))
    monkeypatch.setattr("fcon_server.worker.event_seals.connection_values", lost)

    shop.sealed(task)

    assert (task_state(shop, task.id), version_states(shop, "orders")) == ("claimed", ["open"])


# -- a token the system turned down (oauth2-tokens, design decision 8; B4, C4) ------------------------------

REJECTED = "the system turned down the access token"
PAUSED = "the system refused the sign-in: check the connection's client details"


def handed_a_token(token_id: UUID) -> Callable[..., object]:
    """The worker's connection values, as a connection that signs in gives them: the token `token_id`."""

    def given(*_args: object) -> object:
        sign_in: dict[str, object] = {"scheme": "Bearer", "origin": "https://shop.example.test", "allow_http": False}
        return TaskValues(
            {"environment": {}}, {"access_token": "acc3ss-t0k3n"}, sign_in, HandedToken("shop", "read", token_id)
        )

    return given


def turned_down(*args: object) -> ReadEnding:
    """A read whose token the system turned down."""
    return ReadEnding("token_rejected", reason=REJECTED)


def holds_token(shop: Shop, token_id: UUID) -> None:
    """The read side of "shop" holds the token `token_id`, good for an hour."""
    with psycopg.connect(shop.database_url) as connection:
        connection.execute(
            "INSERT INTO fcon.connection_token (tenant_id, id, connection, side, token_id, access_sealed, access_key_id,"
            " expires_at, created_at, created_by, updated_at, updated_by, row_version)"
            " VALUES (%(t)s, %(id)s, 'shop', 'read', %(token)s, 'sealed', 'key', now() + interval '1 hour',"
            " now(), 'test', now(), 'test', 1)",
            {"t": shop.tenant.tenant_id, "id": new_id(), "token": token_id},
        )


@dataclass(frozen=True)
class Paused:
    paused_token_id: UUID | None


def test_a_seal_whose_token_is_turned_down_runs_again_at_once(shop: Shop, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("fcon_server.worker.event_seals.connection_values", handed_a_token(new_id()))
    monkeypatch.setattr("fcon_server.hosting.session.run_read", turned_down)

    task = shop.push_and_seal("orders", an_order("evt-1", "paid"))

    assert (task_state(shop, task.id), open_seal_tasks(shop)) == ("queued", 1)


def test_a_seal_whose_token_is_turned_down_gives_its_events_back_untried(shop: Shop, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("fcon_server.worker.event_seals.connection_values", handed_a_token(new_id()))
    monkeypatch.setattr("fcon_server.hosting.session.run_read", turned_down)

    shop.push_and_seal("orders", an_order("evt-1", "paid"))

    assert [(row.state, row.tries) for row in events(shop)] == [("waiting", 0)]


@dataclass(frozen=True)
class RerunUsed:
    sign_in_rerun_used: bool


def test_a_seal_turned_down_while_its_slices_next_seal_is_queued_leaves_that_seal_its_rerun_used(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
):
    """Review round 1: the next seal runs in its stead, so a second rejection pauses the side, as this one's would."""
    monkeypatch.setattr("fcon_server.worker.event_seals.connection_values", handed_a_token(new_id()))
    monkeypatch.setattr("fcon_server.hosting.session.run_read", turned_down)
    shop.push("orders", an_order("evt-1", "paid"))
    task = shop.claimed()
    shop.push_only("orders", an_order("evt-2", "paid"))  # its slice's next seal task is queued

    shop.sealed(task)

    with shop.store.transaction(shop.tenant) as tx:
        found = tx.fetch_all(
            RerunUsed,
            "SELECT sign_in_rerun_used FROM fcon.task"
            " WHERE tenant_id = %(tenant_id)s AND kind = 'seal' AND state IN ('queued', 'waiting')",
        )
    assert (task_state(shop, task.id), found) == ("cancelled", [RerunUsed(sign_in_rerun_used=True)])


def waits_for_a_lock(database_url: str) -> None:
    """Returns once a statement on the test database waits for a lock."""
    deadline = time.monotonic() + 10
    with psycopg.connect(database_url, autocommit=True) as watching:
        while time.monotonic() < deadline:
            row = watching.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
            ).fetchone()
            if row is not None and row[0] > 0:
                return
            watching.execute("SELECT pg_sleep(0.02)")
    raise AssertionError("no statement waited for a lock")


def test_a_seal_turned_down_while_its_slices_next_seal_is_being_claimed_runs_again_itself(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
):
    """Review round 2: the next seal claimed meanwhile can't take its rerun, so this one is queued again, not cancelled."""
    monkeypatch.setattr("fcon_server.worker.event_seals.connection_values", handed_a_token(new_id()))
    monkeypatch.setattr("fcon_server.hosting.session.run_read", turned_down)
    shop.push("orders", an_order("evt-1", "paid"))
    task = shop.claimed()
    shop.push_only("orders", an_order("evt-2", "paid"))  # its slice's next seal task is queued
    with psycopg.connect(shop.database_url) as claiming:  # a worker claiming that next seal, not yet committed
        claiming.execute(
            "UPDATE fcon.task SET state = 'claimed', claim_token = gen_random_uuid(),"
            " lease_ends_at = now() + interval '1 minute'"
            " WHERE tenant_id = %(t)s AND kind = 'seal' AND state = 'queued' AND id <> %(id)s",
            {"t": shop.tenant.tenant_id, "id": task.id},
        )
        sealing = threading.Thread(target=shop.sealed, args=(task,))
        sealing.start()
        waits_for_a_lock(shop.database_url)
        claiming.commit()
        sealing.join(timeout=10)

    assert task_state(shop, task.id) == "queued"


def test_a_seal_whose_new_token_is_turned_down_too_fails(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, force_task: Callable[..., None]
):
    token_id = new_id()
    holds_token(shop, token_id)
    monkeypatch.setattr("fcon_server.worker.event_seals.connection_values", handed_a_token(token_id))
    monkeypatch.setattr("fcon_server.hosting.session.run_read", turned_down)
    shop.push("orders", an_order("evt-1", "paid"))
    task = shop.claimed()
    force_task(shop.tenant, task.id, sign_in_rerun_used=True)

    shop.sealed(task)

    assert (task_state(shop, task.id), [(row.state, row.tries) for row in events(shop)]) == (
        "failed",
        [("waiting", 0)],
    )
    assert open_seal_tasks(shop) == 1  # the slice's next seal takes its events, and reads the pause


def test_a_seal_whose_new_token_is_turned_down_too_pauses_the_side(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, force_task: Callable[..., None]
):
    token_id = new_id()
    holds_token(shop, token_id)
    monkeypatch.setattr("fcon_server.worker.event_seals.connection_values", handed_a_token(token_id))
    monkeypatch.setattr("fcon_server.hosting.session.run_read", turned_down)
    shop.push("orders", an_order("evt-1", "paid"))
    task = shop.claimed()
    force_task(shop.tenant, task.id, sign_in_rerun_used=True)

    shop.sealed(task)

    with shop.store.transaction(shop.tenant) as tx:
        found = tx.fetch_one(
            Paused, "SELECT paused_token_id FROM fcon.connection_token WHERE tenant_id = %(tenant_id)s"
        )
    assert found is not None and found.paused_token_id == token_id


# -- a budget's wait (call-budgets, design decision 6) ------------------------------------------------------


@dataclass(frozen=True)
class BudgetWait:
    state: str
    waits_for_budget: str | None
    not_before: datetime
    tries_spent: int
    open_versions: int


_BUDGET_WAIT = """
    SELECT state, waits_for_budget, not_before, tries_spent,
        (SELECT count(*) FROM fcon.version AS version
         WHERE version.tenant_id = %(tenant_id)s AND version.read_id = task.id AND version.state = 'open')::int
            AS open_versions
    FROM fcon.task AS task WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""
NEW_YEAR = datetime(2026, 1, 1, tzinfo=UTC)  # before the full day ends, so a park waits until it (a time passed)


def waiting_for_its_budget(*args: object) -> ReadEnding:
    """The fetch reached a limit of the budget its dataset names: its host ended it waiting."""
    return ReadEnding("waiting", reason="waiting for budget shop-api", waited=MustWait("shop-api", NEW_YEAR))


def test_a_seal_waiting_for_its_budget_gives_its_events_back_untried_and_waits_its_read_cleaned_up(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("fcon_server.hosting.session.run_read", waiting_for_its_budget)
    with shop.store.transaction(shop.tenant) as tx:  # full, so the park finds no room either
        tx.insert(BUDGET, {"name": "shop-api", "per_day": 1})
    take(shop.store, shop.tenant.tenant_id, "shop-api", "high", want=1, cost=1)

    task = shop.push_and_seal("orders", an_order("evt-1", "paid"))

    with shop.store.transaction(shop.tenant) as tx:
        found = tx.fetch_one(BudgetWait, _BUDGET_WAIT, {"id": task.id})
    assert found == BudgetWait("waiting", "shop-api", NEW_YEAR, 0, 0)
    assert [(each.state, each.tries) for each in events(shop)] == [("waiting", 0)]
    assert open_seal_tasks(shop) == 0  # the slice's one open seal is the one waiting


@dataclass(frozen=True)
class HandedWait:
    state: str
    waits_for_budget: str | None
    not_before: datetime
    budget_waits_without_progress: int


_OPEN_SEAL = """
    SELECT state, waits_for_budget, not_before, budget_waits_without_progress FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND kind = 'seal' AND state IN ('queued', 'waiting')
"""


def test_a_seal_waiting_for_its_budget_while_its_slices_next_seal_is_queued_hands_that_seal_its_wait(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
):
    """Adversarial round 3, L1-4: else each next seal runs into the full budget at once, unseen, for ever."""
    monkeypatch.setattr("fcon_server.hosting.session.run_read", waiting_for_its_budget)
    with shop.store.transaction(shop.tenant) as tx:
        tx.insert(BUDGET, {"name": "shop-api", "per_day": 1})
    take(shop.store, shop.tenant.tenant_id, "shop-api", "high", want=1, cost=1)
    shop.push("orders", an_order("evt-1", "paid"))
    task = shop.claimed()
    shop.push_only("orders", an_order("evt-2", "paid"))  # its slice's next seal task is queued

    shop.sealed(task)

    with shop.store.transaction(shop.tenant) as tx:
        handed = tx.fetch_all(HandedWait, _OPEN_SEAL, {})
    assert task_state(shop, task.id) == "cancelled"
    assert handed == [HandedWait("waiting", "shop-api", NEW_YEAR, 1)]


def test_a_seal_whose_budget_allows_few_calls_claims_only_what_one_window_can_fetch(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
):
    """The owner, 23-Dec-2026 (option B): a seal's fetch is cut to the window, one call a batch; the next seal takes the rest."""

    def two_calls_a_day(*_: object) -> BatchLimit:
        return BatchLimit("shop-api", 2, "day")

    monkeypatch.setattr("fcon_server.worker.event_seals.budgets.batch_limit", two_calls_a_day)
    shop.set_setting(shop.tenant, shop.entry("fetched"), "fetch-batch-size", "1")
    shop.holds({"1001": {"order_id": 1001, "status": "paid"}})

    task = shop.push_and_seal("fetched", *[Event(f"evt-{n}", key="1001") for n in (1, 2, 3)])  # one slice

    assert [each.state for each in events(shop, "fetched")] == ["done", "done", "waiting"]
    assert open_seal_tasks(shop) == 1
    with shop.store.transaction(shop.tenant) as tx:
        lines = tx.fetch_all(
            Message,
            "SELECT message FROM fcon.task_log_line WHERE tenant_id = %(tenant_id)s AND task_id = %(id)s"
            " AND logger = 'fcon.budgets'",
            {"id": task.id},
        )
    assert [each.message for each in lines] == ["split to fit budget shop-api: 2 calls per day; 2 events in this seal"]


def test_a_seal_whose_events_all_fit_its_window_says_nothing_of_a_split(shop: Shop, monkeypatch: pytest.MonkeyPatch):
    """Adversarial round 7, L2-5: a claim that reached its cap with nothing left was not cut."""

    def two_calls_a_day(*_: object) -> BatchLimit:
        return BatchLimit("shop-api", 2, "day")

    monkeypatch.setattr("fcon_server.worker.event_seals.budgets.batch_limit", two_calls_a_day)
    shop.set_setting(shop.tenant, shop.entry("fetched"), "fetch-batch-size", "1")
    shop.holds({"1001": {"order_id": 1001, "status": "paid"}})

    task = shop.push_and_seal("fetched", *[Event(f"evt-{n}", key="1001") for n in (1, 2)])  # exactly the cap

    with shop.store.transaction(shop.tenant) as tx:
        lines = tx.fetch_all(
            Message,
            "SELECT message FROM fcon.task_log_line WHERE tenant_id = %(tenant_id)s AND task_id = %(id)s"
            " AND logger = 'fcon.budgets'",
            {"id": task.id},
        )
    assert lines == []


def test_events_left_waiting_a_retry_are_no_split(shop: Shop, monkeypatch: pytest.MonkeyPatch):
    """Adversarial round 8, L2-5: an event waiting out a try's wait would not have been claimed without a budget either."""

    def two_calls_a_day(*_: object) -> BatchLimit:
        return BatchLimit("shop-api", 2, "day")

    monkeypatch.setattr("fcon_server.worker.event_seals.budgets.batch_limit", two_calls_a_day)
    shop.set_setting(shop.tenant, shop.entry("fetched"), "fetch-batch-size", "1")
    shop.holds({"1001": {"order_id": 1001, "status": "paid"}, "1002": {"order_id": 1002, "status": "paid"}})
    shop.push("fetched", *[Event(f"evt-{n}", key="1001") for n in (1, 2)])
    shop.push_only("fetched", Event("evt-later", key="1002"))  # stored, its "not before" still ahead
    with psycopg.connect(shop.database_url) as connection:
        connection.execute(
            "UPDATE fcon.inbox_event SET not_before = now() + interval '1 day' WHERE event_id = 'evt-later'"
        )

    task = shop.sealed()

    with shop.store.transaction(shop.tenant) as tx:
        lines = tx.fetch_all(
            Message,
            "SELECT message FROM fcon.task_log_line WHERE tenant_id = %(tenant_id)s AND task_id = %(id)s"
            " AND logger = 'fcon.budgets'",
            {"id": task.id},
        )
    assert lines == []


@dataclass(frozen=True)
class Message:
    message: str


# -- a sync by id (sync-by-id, design decisions 2 and 3) ----------------------------------------------------


def synced(shop: Shop, *ids: str) -> SyncStarted:
    """Syncs the ids of the dataset `fetched`, as an operator, and makes its seal tasks ready to claim at once."""
    asked = SyncAsked(f"{shop.package}.fetched", list(ids))
    started = sync_records(shop.store, Caller(shop.tenant, Role.OPERATOR), asked)
    shop.ready_now()
    return started


def seal_every_slice(shop: Shop) -> list[ClaimedTask]:
    """Runs each seal task ready to claim, until none is left; gives them in the order run."""
    run: list[ClaimedTask] = []
    while True:
        task = shop.next_seal()
        if task is None:
            return run
        run.append(shop.sealed(task))


@dataclass(frozen=True)
class Answer:
    key: str
    outcome: str | None


def answers(shop: Shop, event_ids: str = "fcon-sync-%") -> dict[str, str | None]:
    with shop.store.transaction(shop.tenant) as tx:
        found = tx.fetch_all(
            Answer,
            "SELECT key, outcome FROM fcon.inbox_event WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s"
            " AND event_id LIKE %(event_ids)s",
            {"dataset_id": shop.entry("fetched"), "event_ids": event_ids},
        )
    return {each.key: each.outcome for each in found}


def test_each_id_of_a_sync_is_answered_by_what_its_seal_found(shop: Shop):
    held: dict[str, dict[str, object]] = {
        key: {"order_id": int(key), "status": "paid"} for key in ("1001", "1002", "1003")
    }
    shop.holds(held)
    shop.push("fetched", *[Event(f"evt-{key}", key=key) for key in held])
    seal_every_slice(shop)
    shop.holds({"1001": {"order_id": 1001, "status": "shipped"}, "1002": held["1002"]})  # 1003 gone, 1004 never there

    synced(shop, "1001", "1002", "1003", "1004")
    seal_every_slice(shop)

    assert answers(shop) == {"1001": "changed", "1002": "unchanged", "1003": "deleted", "1004": "not_found"}


def test_a_syncs_seal_is_manual_work(shop: Shop):
    shop.holds({})

    synced(shop, "1001")
    [task] = seal_every_slice(shop)

    assert task.trigger == "manual"


def test_a_webhooks_event_is_answered_too(shop: Shop):
    shop.holds({"1001": {"order_id": 1001, "status": "paid"}})

    shop.push_and_seal("fetched", Event("evt-1", key="1001"))

    assert answers(shop, "evt-%") == {"1001": "changed"}


def test_an_older_event_of_a_record_held_is_answered_unchanged(shop: Shop):
    shop.push_and_seal("orders", an_order("evt-1", "paid", sequence=10))

    shop.push_and_seal("orders", an_order("evt-2", "new", sequence=9))

    with shop.store.transaction(shop.tenant) as tx:
        found = tx.fetch_all(
            Answer,
            "SELECT key, outcome FROM fcon.inbox_event WHERE tenant_id = %(tenant_id)s AND event_id = 'evt-2'",
        )
    assert found == [Answer("1001", "unchanged")]


def test_a_claim_cut_short_takes_a_syncs_event_before_an_earlier_webhooks(shop: Shop):
    shop.holds({})
    shop.push("fetched", Event("evt-1", key="1001"))
    started = synced(shop, "1001")
    task = shop.claimed()

    with shop.store.transaction(shop.tenant) as tx:
        (taken,) = claim_events(tx, _partition(shop, task), new_id(), timedelta(minutes=5), most=1, fetches=True)

    assert (taken.is_manual, task.trigger, started.keys) == (True, "manual", ("1001",))


def test_a_sync_leaves_a_crashed_seal_waiting_out_the_engines_retry_wait(shop: Shop):
    """Adversarial G1, as for a webhook's event: the sync raises the task to manual work, but no sooner."""
    shop.crashes()
    shop.push("fetched", Event("evt-1", key="1001"))
    task = shop.sealed()

    sync_records(shop.store, Caller(shop.tenant, Role.OPERATOR), SyncAsked(f"{shop.package}.fetched", ["1001"]))

    with shop.store.transaction(shop.tenant) as tx:
        found = tx.fetch_one(
            RaisedTask,
            "SELECT trigger, not_before - statement_timestamp() AS wait FROM fcon.task"
            " WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": task.id},
        )
    assert found is not None
    assert (found.trigger, found.wait > timedelta(seconds=20)) == ("manual", True)


@dataclass(frozen=True)
class RaisedTask:
    trigger: str
    wait: timedelta


# -- a force push (sync-by-id, design decision 4) -------------------------------------------------------------


def force_pushed(shop: Shop, *ids: str, routes: tuple[str, ...] = ()) -> SyncStarted:
    """Force pushes the ids of the dataset `fetched` to these routes, or every route, and makes its seal ready now."""
    asked = SyncAsked(
        f"{shop.package}.fetched", list(ids), force=True, routes=[f"{shop.package}.{each}" for each in routes]
    )
    started = sync_records(shop.store, Caller(replace(shop.tenant, reason="lost downstream"), Role.OPERATOR), asked)
    shop.ready_now()
    return started


@dataclass(frozen=True)
class Made:
    route: str
    key: str | None


def deliveries_of(shop: Shop, kind: str) -> list[tuple[str, str | None]]:
    """The deliveries of the dataset `fetched` of this kind: each one's route, by local name, and a forced one's keys."""
    with shop.store.transaction(shop.tenant) as tx:
        found = tx.fetch_all(
            Made,
            "SELECT e.name AS route, f.key FROM fcon.delivery d"
            " JOIN fcon.catalog_entry e ON e.tenant_id = %(tenant_id)s AND e.id = d.route_id"
            " LEFT JOIN fcon.forced_record f ON f.tenant_id = %(tenant_id)s AND f.delivery_id = d.id"
            " WHERE d.tenant_id = %(tenant_id)s AND d.dataset_id = %(dataset_id)s AND d.kind = %(kind)s"
            " ORDER BY e.name, f.key",
            {"dataset_id": shop.entry("fetched"), "kind": kind},
        )
    return [(each.route.removeprefix(f"{shop.package}."), each.key) for each in found]


def test_a_force_push_sends_a_record_found_unchanged_again_to_the_routes_ticked_only(shop: Shop):
    held: dict[str, dict[str, object]] = {key: {"order_id": int(key), "status": "paid"} for key in ("1001", "1002")}
    shop.holds(held)
    shop.push("fetched", *[Event(f"evt-{key}", key=key) for key in held])
    seal_every_slice(shop)

    force_pushed(shop, "1001", routes=("crm",))
    seal_every_slice(shop)

    assert deliveries_of(shop, "forced") == [("crm", "1001")]


def test_a_force_pushed_record_that_changed_goes_to_every_route_by_its_live_delivery(shop: Shop):
    shop.holds({"1001": {"order_id": 1001, "status": "paid"}})
    shop.push("fetched", Event("evt-1001", key="1001"))
    seal_every_slice(shop)
    shop.holds({"1001": {"order_id": 1001, "status": "shipped"}})

    force_pushed(shop, "1001", routes=("crm",))
    seal_every_slice(shop)

    assert (deliveries_of(shop, "forced"), len(deliveries_of(shop, "live"))) == ([], 4)


def test_a_sync_that_is_no_force_push_sends_no_record_found_unchanged(shop: Shop):
    shop.holds({"1001": {"order_id": 1001, "status": "paid"}})
    shop.push("fetched", Event("evt-1001", key="1001"))
    seal_every_slice(shop)

    synced(shop, "1001")
    seal_every_slice(shop)

    assert deliveries_of(shop, "forced") == []
