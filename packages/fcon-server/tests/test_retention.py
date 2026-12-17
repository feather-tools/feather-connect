"""Retention (events-and-readiness design decision 9, ADR 0039): the job that empties whole days.

A day of record blocks is emptied only when no version with a block in it is still needed: one
test per thing that keeps it (owner, 17-Dec-2026), and one where nothing does. Answers, the inbox,
the ids taken once and task log lines follow their own keeping times.

The tests share a database of their module's own, upgraded on a clock in the past so its days
exist; each test writes on a day of its own (`day`), with a store whose clock it moves, and runs
the job with a clock days later.
"""

import itertools
import logging
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg import sql
from server_kit import Ledger, a_catalog, a_pushed_catalog, an_order

from fcon_server.data import snapshot
from fcon_server.delivery import holds, sending, starting
from fcon_server.delivery.holds import Waiting
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.events import retention
from fcon_server.events.inbox import Event, pushed_dataset, store_events
from fcon_server.events.retention import BATCH, StoredVersion, run_retention, why_kept
from fcon_server.store.clock import FixedClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.migrate import upgrade
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.tables import (
    CATALOG_ENTRY,
    HOLD,
    OPERATOR_SETTING,
    PACKAGE_VERSION,
    SET_ASIDE_RECORD,
    TENANT,
    WAITING_RECORD,
)
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

FIRST_DAY = datetime(2026, 9, 1, 9, 30, tzinfo=UTC)  # the module's database has days from here, 90 of them
KEEP_RECORDS = timedelta(days=14)  # the product's default keep-records
LATER = KEEP_RECORDS + timedelta(days=6)  # past every default keep-records, before every keep-answers

_days = itertools.count()


@pytest.fixture(scope="module")
def past_url(module_database_url: str) -> str:
    """The module's database, upgraded on the first day's clock, so the days the tests write on exist."""
    upgrade(module_database_url, FixedClock(FIRST_DAY))
    return module_database_url


@pytest.fixture
def day() -> datetime:
    """A morning of the test's own, later than every earlier test's: what it writes there is its own."""
    return FIRST_DAY + timedelta(days=next(_days))


@pytest.fixture
def later_day(day: datetime) -> datetime:
    """A second morning of the test's own, after `day`."""
    return FIRST_DAY + timedelta(days=next(_days))


def a_store(url: str, at: datetime) -> tuple[Store, FixedClock]:
    """A store on the database whose clock says `at`, and the clock, to move."""
    clock = FixedClock(at)
    return Store(OneConnectionEach(url, "fcon-test"), clock, new_id), clock


def retention_at(url: str, at: datetime) -> None:
    """Runs the job once, its clock saying `at`."""
    run_retention(a_store(url, at)[0])


def rows(url: str, query: str, *params: object) -> list[tuple[Any, ...]]:
    """The rows of a plain query on the database, outside the store."""
    with psycopg.connect(url) as connection:
        return connection.execute(query.encode(), params).fetchall()


@dataclass
class Shop:
    """A tenant's dataset of orders by day with its route `warehouse`, on a store whose clock the test moves."""

    url: str
    store: Store
    clock: FixedClock
    tenant: Context
    ledger: Ledger

    def version(self) -> UUID:
        """The id of the dataset's one version."""
        found = rows(self.url, "SELECT id FROM fcon.version WHERE dataset_id = %s", self.ledger.dataset_id)
        assert len(found) == 1, found
        return found[0][0]

    def state(self) -> tuple[str, int]:
        """(state, record blocks) of the dataset's one version."""
        found = rows(
            self.url,
            "SELECT version.state, (SELECT count(*) FROM fcon.record_block AS block WHERE block.version_id = version.id)"
            " FROM fcon.version AS version WHERE version.dataset_id = %s",
            self.ledger.dataset_id,
        )
        assert len(found) == 1, found
        return found[0][0], found[0][1]

    def sealed(self, order_id: int = 1001) -> UUID:
        """Seals one order of the day into the dataset; gives the warehouse's delivery of it."""
        return self.ledger.seal(an_order(order_id, day=f"{self.clock.now():%Y-%m-%d}"))

    def delivered(self) -> UUID:
        """Seals one order and applies it at the warehouse; gives the delivery."""
        delivery = self.sealed()
        self.ledger.apply(delivery)
        return delivery

    def add(self, table: Any, values: dict[str, object]) -> UUID:
        """Adds a row of the tenant's through the store; gives its id."""
        with self.store.transaction(self.tenant) as tx:
            return UUID(str(tx.insert(table, values)["id"]))


def a_tenant(store: Store) -> Context:
    """A new tenant of its own, and its context."""
    context = Context(tenant_id=f"test-{secrets.token_hex(8)}", actor="system:test", request_id="test-retention")
    with store.transaction(context) as tx:
        tx.insert(TENANT, {"kind": "production"})
    return context


@pytest.fixture
def shop(past_url: str, day: datetime) -> Shop:
    """A shop of the test's own, its clock on the test's day."""
    store, clock = a_store(past_url, day)
    tenant = a_tenant(store)
    dataset_id, routes = a_catalog(store, tenant, {"warehouse": {}})
    return Shop(past_url, store, clock, tenant, Ledger(store, tenant, dataset_id, routes["warehouse"]))


EMPTIED = ("expired", 0)


def kept(state: tuple[str, int]) -> bool:
    """Whether the version is still sealed with its records."""
    return state[0] == "sealed" and state[1] > 0


# -- the record blocks' day: what keeps it, and the day emptied once nothing does --------------------


def test_a_day_nothing_needs_is_emptied_its_versions_expired(shop: Shop, day: datetime):
    shop.delivered()

    retention_at(shop.url, day + LATER)

    assert shop.state() == EMPTIED


def test_a_delivery_not_done_keeps_the_day(shop: Shop, day: datetime):
    shop.sealed()  # the warehouse has not taken it

    retention_at(shop.url, day + LATER)

    assert kept(shop.state())


def test_the_keep_time_counts_from_the_last_delivery_done(shop: Shop, day: datetime):
    delivery = shop.sealed()
    shop.clock.at = day + timedelta(days=10)
    shop.ledger.apply(delivery)

    retention_at(shop.url, day + LATER)  # 10 days after the warehouse took it, under 14

    assert kept(shop.state())


def test_the_keep_time_counts_from_the_seal_when_no_route_has_a_delivery(past_url: str, day: datetime):
    store, _ = a_store(past_url, day)
    tenant = a_tenant(store)
    dataset_id, _ = a_catalog(store, tenant, {})
    lone = Shop(past_url, store, FixedClock(day), tenant, Ledger(store, tenant, dataset_id, new_id()))
    lone.ledger.read_in(an_order(1001, day=f"{day:%Y-%m-%d}"))

    retention_at(past_url, day + KEEP_RECORDS - timedelta(hours=1))
    before = lone.state()
    retention_at(past_url, day + LATER)

    assert (kept(before), lone.state()) == (True, EMPTIED)


def test_the_keep_time_is_the_datasets_own(shop: Shop, day: datetime):
    shop.delivered()
    shop.add(OPERATOR_SETTING, {"entry_id": shop.ledger.dataset_id, "setting": "keep-records", "value": "30d"})

    retention_at(shop.url, day + LATER)

    assert kept(shop.state())


def test_an_open_hold_on_its_delivery_keeps_the_day(shop: Shop, day: datetime):
    delivery = shop.delivered()
    shop.add(
        HOLD,
        {
            "kind": "records",
            "route_id": shop.ledger.route_id,
            "dataset_id": shop.ledger.dataset_id,
            "delivery_id": delivery,
            "state": "waiting",
        },
    )

    retention_at(shop.url, day + LATER)

    assert kept(shop.state())


def test_an_open_set_aside_record_keeps_the_day(shop: Shop, day: datetime):
    shop.delivered()
    shop.add(
        SET_ASIDE_RECORD,
        {
            "dataset_id": shop.ledger.dataset_id,
            "route_id": shop.ledger.route_id,
            "version_id": shop.version(),
            "block_number": 0,
            "row_index": 0,
            "key": "1001",
            "reason_kind": "refused",
            "reason": "unknown product",
            "state": "open",
        },
    )

    retention_at(shop.url, day + LATER)

    assert kept(shop.state())


def test_a_waiting_record_keeps_the_day(shop: Shop, day: datetime):
    delivery = shop.delivered()
    shop.add(
        WAITING_RECORD,
        {
            "route_id": shop.ledger.route_id,
            "delivery_id": delivery,
            "version_id": shop.version(),
            "block_number": 0,
            "row_index": 0,
            "key": "1001",
            "waits_for": "parent",
            "parent_key": "C-1",
            "parent_route_id": shop.ledger.route_id,
            "state": "waiting",
        },
    )

    retention_at(shop.url, day + LATER)

    assert kept(shop.state())


def test_a_released_delivery_not_done_keeps_the_day(shop: Shop, day: datetime):
    """A record released (its parent taken, or its hold approved) goes in a delivery of its own, with no version."""
    delivery = shop.delivered()
    record: dict[str, object] = {
        "route_id": shop.ledger.route_id,
        "delivery_id": delivery,
        "version_id": shop.version(),
        "block_number": 0,
        "row_index": 0,
        "key": "1001",
        "waits_for": "parent",
        "parent_key": "C-1",
        "parent_route_id": shop.ledger.route_id,
        "state": "waiting",
    }
    waiting = shop.add(WAITING_RECORD, record)
    partition_id = rows(shop.url, "SELECT partition_id FROM fcon.version WHERE id = %s", shop.version())[0][0]
    released = Waiting(waiting, shop.ledger.route_id, delivery, shop.version(), 0, 0, "1001", 1, 1)
    with shop.store.transaction(shop.tenant) as tx:
        holds.release(tx, shop.ledger.dataset_id, partition_id, [released], may_hold=False)

    retention_at(shop.url, day + LATER)

    assert kept(shop.state())


def test_a_snapshot_pin_at_its_commit_keeps_the_day(shop: Shop, day: datetime):
    shop.delivered()
    with shop.store.transaction(shop.tenant) as tx:
        snapshot.pin(tx, shop.ledger.dataset_id, 1, "a replay of commit 1")

    retention_at(shop.url, day + LATER)

    assert kept(shop.state())


def test_a_snapshot_pin_being_taken_keeps_the_day(shop: Shop, day: datetime):
    """A pin not yet committed at the day's last check is waited for; the day is never emptied under it."""
    shop.delivered()

    with shop.store.transaction(shop.tenant) as tx:
        snapshot.pin(tx, shop.ledger.dataset_id, 1, "a replay of commit 1")
        retention_at(shop.url, day + LATER)

    assert kept(shop.state())


def test_a_snapshot_pin_below_its_commit_keeps_nothing(shop: Shop, day: datetime):
    shop.delivered()
    with shop.store.transaction(shop.tenant) as tx:
        snapshot.pin(tx, shop.ledger.dataset_id, 0, "the state before the first commit")

    retention_at(shop.url, day + LATER)

    assert shop.state() == EMPTIED


def test_a_version_its_slices_snapshot_cannot_cover_keeps_the_day(shop: Shop, day: datetime, past_url: str):
    """The slice's base is built before the day is emptied; an earlier version lost makes it impossible."""
    shop.delivered()
    lost = shop.version()
    shop.ledger.apply(shop.sealed(1002))
    newer = rows(past_url, "SELECT id FROM fcon.version WHERE dataset_id = %s AND number = 2", shop.ledger.dataset_id)[
        0
    ][0]
    with psycopg.connect(past_url) as connection:
        connection.execute("UPDATE fcon.version SET state = 'lost' WHERE id = %s", [lost])

    retention_at(shop.url, day + LATER)

    assert rows(past_url, "SELECT state FROM fcon.version WHERE id = %s", newer) == [("sealed",)]


def first_version(shop: Shop) -> tuple[str, int]:
    """(state, record blocks) of the dataset's version 1."""
    return rows(
        shop.url,
        "SELECT version.state, (SELECT count(*) FROM fcon.record_block AS block WHERE block.version_id = version.id)"
        " FROM fcon.version AS version WHERE version.dataset_id = %s AND version.number = 1",
        shop.ledger.dataset_id,
    )[0]


def test_a_delivery_not_done_in_its_slice_keeps_the_snapshot_from_moving_past_it(
    shop: Shop, day: datetime, later_day: datetime
):
    """The waiting delivery of a later commit may delete a record: it needs the slice's state before it."""
    shop.delivered()
    shop.clock.at = later_day
    shop.ledger.seal(an_order(1001, day=f"{day:%Y-%m-%d}", amount="12.00"))  # the same slice, on a later day

    retention_at(shop.url, day + LATER)

    assert kept(first_version(shop))


def test_an_open_set_aside_record_of_a_state_sent_keeps_the_snapshot_from_moving_past_it(
    shop: Shop, day: datetime, later_day: datetime
):
    """A record a starting delivery set aside has no version: it is sent again from the slice's state at its commit."""
    shop.delivered()
    shop.clock.at = later_day
    shop.ledger.apply(shop.ledger.seal(an_order(1002, day=f"{day:%Y-%m-%d}")))
    shop.ledger.run(lambda tx: starting.start_route(tx, shop.ledger.route_id, "restarted"))
    shop.ledger.apply(shop.ledger.deliveries()[-1])
    shop.add(
        SET_ASIDE_RECORD,
        {
            "dataset_id": shop.ledger.dataset_id,
            "route_id": shop.ledger.route_id,
            "delivery_id": shop.ledger.deliveries()[-1],
            "block_number": 0,
            "row_index": 0,
            "key": "1001",
            "reason_kind": "refused",
            "reason": "unknown product",
            "state": "open",
        },
    )

    retention_at(shop.url, day + LATER)

    assert kept(first_version(shop))


def test_a_version_sealed_while_retention_runs_keeps_the_state_before_it(
    shop: Shop, day: datetime, later_day: datetime, monkeypatch: pytest.MonkeyPatch
):
    """Version 2, sealed after the day's first scan, deletes order 1002: its delivery reads 1002's last content."""
    slice_day = f"{day:%Y-%m-%d}"
    shop.ledger.apply(shop.ledger.seal(an_order(1001, day=slice_day), an_order(1002, day=slice_day)))

    def sealed_meanwhile(*args: Any, **kwargs: Any) -> UUID:
        monkeypatch.setattr(retention, "compact", snapshot.compact)
        shop.clock.at = later_day
        shop.ledger.seal(an_order(1001, day=slice_day), slices=[{"day": slice_day}])  # 1002 is gone
        return snapshot.compact(*args, **kwargs)

    monkeypatch.setattr(retention, "compact", sealed_meanwhile)

    retention_at(shop.url, day + LATER)

    attempt = shop.ledger.started(shop.ledger.deliveries()[-1])
    block = shop.ledger.run(lambda tx: sending.block_changes(tx, attempt, 0))
    assert [(change.key, change.op, change.fields["amount"]) for change in block.changes] == [
        ("1002", "delete", "10.00")
    ]


def test_a_lost_version_keeps_nothing_and_stays_lost(shop: Shop, day: datetime, past_url: str):
    shop.delivered()
    delivered = shop.version()
    shop.ledger.seal(an_order(1002, day="2026-01-05"))  # a slice of its own, never taken
    with psycopg.connect(past_url) as connection:
        connection.execute(
            "UPDATE fcon.version SET state = 'lost' WHERE dataset_id = %s AND id <> %s",
            [shop.ledger.dataset_id, delivered],
        )

    retention_at(shop.url, day + LATER)

    states = rows(
        past_url, "SELECT state FROM fcon.version WHERE dataset_id = %s ORDER BY state", shop.ledger.dataset_id
    )
    assert states == [("expired",), ("lost",)]


def test_a_day_is_emptied_once_the_slices_snapshot_covers_its_versions(shop: Shop, day: datetime, past_url: str):
    shop.delivered()

    retention_at(shop.url, day + LATER)

    bases = rows(
        past_url,
        "SELECT commit_number FROM fcon.snapshot_base WHERE dataset_id = %s AND state = 'current'",
        shop.ledger.dataset_id,
    )
    assert bases == [(1,)]


def test_a_needed_version_of_another_tenant_keeps_the_whole_day(shop: Shop, day: datetime, past_url: str):
    shop.delivered()
    store, _ = a_store(past_url, day)
    other = a_tenant(store)
    dataset_id, routes = a_catalog(store, other, {"warehouse": {}})
    Ledger(store, other, dataset_id, routes["warehouse"]).seal(an_order(2001, day=f"{day:%Y-%m-%d}"))

    retention_at(shop.url, day + LATER)

    assert kept(shop.state())


def test_an_expired_version_has_its_audit_record_in_its_tenant(shop: Shop, day: datetime):
    shop.delivered()

    retention_at(shop.url, day + LATER)

    audit = rows(
        shop.url,
        "SELECT tenant_id, created_by, after ->> 'state' FROM fcon.audit"
        " WHERE table_name = 'fcon.version' AND row_key = %s AND action = 'update' ORDER BY created_at DESC LIMIT 1",
        str(shop.version()),
    )
    assert audit == [(shop.tenant.tenant_id, "system:retention", "expired")]


def test_a_day_in_use_is_left_for_next_time(shop: Shop, day: datetime):
    shop.delivered()

    with psycopg.connect(shop.url) as reader:
        day_table = sql.Identifier("fcon", f"record_block_{day:%Y%m%d}")
        reader.execute(sql.SQL("SELECT count(*) FROM {}").format(day_table))  # holds the day until it ends
        retention_at(shop.url, day + LATER)
        left = shop.state()

    retention_at(shop.url, day + LATER)
    assert (left[0], shop.state()) == ("sealed", EMPTIED)


def test_a_route_that_has_not_taken_a_version_past_its_time_is_logged(
    shop: Shop, day: datetime, caplog: pytest.LogCaptureFixture
):
    shop.sealed()
    midnight = (day + LATER).replace(hour=0, minute=10)

    with caplog.at_level(logging.WARNING, logger="fcon.retention"):
        retention_at(shop.url, midnight)

    route = rows(shop.url, "SELECT name FROM fcon.catalog_entry WHERE id = %s", shop.ledger.route_id)[0][0]
    assert any(route in record.getMessage() for record in caplog.records)


def test_a_stuck_route_is_logged_in_the_first_hour_of_the_day_only(
    shop: Shop, day: datetime, caplog: pytest.LogCaptureFixture
):
    shop.sealed()

    with caplog.at_level(logging.WARNING, logger="fcon.retention"):
        retention_at(shop.url, (day + LATER).replace(hour=5))

    assert [record for record in caplog.records if "has not taken" in record.getMessage()] == []


# -- the check itself, as a plain function --------------------------------------------------------------


NOW = datetime(2026, 11, 20, tzinfo=UTC)
BUSY = new_id()  # a slice with work outstanding


def a_version(**changes: Any) -> StoredVersion:
    """A sealed version nothing keeps as of NOW: delivered, past its keep time, unpinned and covered."""
    values: dict[str, Any] = {
        "tenant_id": "default",
        "id": new_id(),
        "dataset_id": new_id(),
        "partition_id": new_id(),
        "state": "sealed",
        "commit_number": 1,
        "row_version": 2,
        "sealed_at": NOW - timedelta(days=30),
        "keep_records": None,
        "routes_not_done": [],
        "last_delivery_done_at": NOW - timedelta(days=20),
        "open_holds": 0,
        "open_set_aside": 0,
        "waiting_records": 0,
        "is_pinned": False,
        "uncovered_slices": [],
        "busy_slices": [],
    }
    return StoredVersion(**(values | changes))


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({}, None),
        ({"state": "open"}, "it is still being read"),
        ({"state": "lost"}, None),
        ({"routes_not_done": ["shop.warehouse"]}, "shop.warehouse has not taken it"),
        ({"last_delivery_done_at": NOW - timedelta(days=13)}, "its keep time has not passed"),
        ({"last_delivery_done_at": None, "sealed_at": NOW - timedelta(days=13)}, "its keep time has not passed"),
        ({"keep_records": "21d"}, "its keep time has not passed"),
        ({"open_holds": 1}, "an open hold points to its records"),
        ({"open_set_aside": 1}, "a set-aside record points to its records"),
        ({"waiting_records": 1}, "a waiting record points to its records"),
        ({"is_pinned": True}, "a snapshot pin is at or above its commit"),
        ({"uncovered_slices": [new_id()]}, "the snapshot still reads it"),
        (
            {"uncovered_slices": [BUSY], "busy_slices": [BUSY]},
            "work outstanding in its slice may need the state before a new snapshot",
        ),
    ],
    ids=lambda value: str(value)[:40],
)
def test_why_a_version_is_kept(changes: dict[str, object], why: str | None):
    assert why_kept(a_version(**changes), NOW) == why


# -- answers, the inbox, the ids taken once, task log lines ------------------------------------------


def answers(shop: Shop, delivery: UUID) -> int:
    return rows(shop.url, "SELECT count(*) FROM fcon.delivery_answer WHERE delivery_id = %s", delivery)[0][0]


def test_answers_are_emptied_after_the_routes_keep_time(shop: Shop, day: datetime):
    delivery = shop.delivered()

    retention_at(shop.url, day + timedelta(days=31))

    assert answers(shop, delivery) == 0


def test_answers_are_kept_until_the_longest_keep_time_of_their_routes(shop: Shop, day: datetime):
    delivery = shop.delivered()
    shop.add(OPERATOR_SETTING, {"entry_id": shop.ledger.route_id, "setting": "keep-answers", "value": "40d"})

    retention_at(shop.url, day + timedelta(days=31))

    assert answers(shop, delivery) > 0


def test_answers_of_a_delivery_being_reversed_are_kept(shop: Shop, day: datetime):
    """A reverse sends back what the answers say the destination took."""
    delivery = shop.delivered()
    shop.ledger.move(delivery, "reversing")

    retention_at(shop.url, day + timedelta(days=31))

    assert answers(shop, delivery) > 0


def test_an_answers_day_in_use_is_left_for_next_time(shop: Shop, day: datetime):
    delivery = shop.delivered()

    with psycopg.connect(shop.url) as reader:
        day_table = sql.Identifier("fcon", f"delivery_answer_{day:%Y%m%d}")
        reader.execute(sql.SQL("SELECT count(*) FROM {}").format(day_table))  # holds the day until it ends
        retention_at(shop.url, day + timedelta(days=31))
        left = answers(shop, delivery)

    assert left > 0


def test_only_a_day_of_a_table_split_by_day_is_emptied(shop: Shop):
    with shop.store.transaction(shop.tenant) as tx, pytest.raises(ValueError, match="split by day"):
        tx.empty_day("version", FIRST_DAY.date())


@pytest.fixture
def inbox(past_url: str, day: datetime) -> Callable[..., str]:
    """A dataset fed by events of a tenant of its own: stores one event on the day, in `state`; gives its id."""
    store, _ = a_store(past_url, day)
    tenant = a_tenant(store)
    catalog = a_pushed_catalog(store, tenant)

    def stored(state: str = "done", event_id: str = "evt-1") -> str:
        with store.transaction(tenant) as tx:
            store_events(tx, pushed_dataset(tx, catalog.dataset), [Event(event_id, record=an_order(1001))])
        with psycopg.connect(past_url) as connection:
            connection.execute("UPDATE fcon.inbox_event SET state = %s WHERE event_id = %s", [state, event_id])
        return event_id

    return stored


def events(url: str, event_id: str) -> int:
    return rows(url, "SELECT count(*) FROM fcon.inbox_event WHERE event_id = %s", event_id)[0][0]


def test_an_inbox_day_of_done_events_is_emptied_after_keep_events(
    inbox: Callable[..., str], past_url: str, day: datetime
):
    event_id = inbox(event_id=f"evt-{secrets.token_hex(4)}")

    retention_at(past_url, day + timedelta(days=8))

    assert events(past_url, event_id) == 0


def test_an_inbox_day_is_kept_before_keep_events(inbox: Callable[..., str], past_url: str, day: datetime):
    event_id = inbox(event_id=f"evt-{secrets.token_hex(4)}")

    retention_at(past_url, day + timedelta(days=6))

    assert events(past_url, event_id) == 1


def test_a_waiting_event_keeps_its_inbox_day(inbox: Callable[..., str], past_url: str, day: datetime):
    event_id = inbox("waiting", event_id=f"evt-{secrets.token_hex(4)}")

    retention_at(past_url, day + timedelta(days=30))

    assert events(past_url, event_id) == 1


def test_ids_taken_once_are_deleted_after_keep_events(inbox: Callable[..., str], past_url: str, day: datetime):
    event_id = inbox(event_id=f"evt-{secrets.token_hex(4)}")

    retention_at(past_url, day + timedelta(days=8))

    assert rows(past_url, "SELECT count(*) FROM fcon.inbox_event_id WHERE event_id = %s", event_id) == [(0,)]


def test_the_id_taken_once_of_a_waiting_event_is_kept(inbox: Callable[..., str], past_url: str, day: datetime):
    """Kept while its event waits, the id still refuses the same event sent again."""
    event_id = inbox("waiting", event_id=f"evt-{secrets.token_hex(4)}")

    retention_at(past_url, day + timedelta(days=8))

    assert rows(past_url, "SELECT count(*) FROM fcon.inbox_event_id WHERE event_id = %s", event_id) == [(1,)]


@pytest.fixture
def logged(past_url: str, day: datetime) -> Callable[[int], UUID]:
    """A flow of a tenant of its own: logs `count` lines of a task on the day; gives the task's id."""
    store, _ = a_store(past_url, day)
    tenant = a_tenant(store)
    with store.transaction(tenant) as tx:
        package = f"flows-{secrets.token_hex(3)}"
        version = tx.insert(PACKAGE_VERSION, {"package": package, "version": "1.0", "checksum": "0" * 64})["id"]
        entry = {"kind": "flow", "name": f"{package}.daily", "package": package, "package_version_id": version}
        flow_id = UUID(str(tx.insert(CATALOG_ENTRY, entry | {"is_in_code": True})["id"]))

    def log(count: int) -> UUID:
        with store.transaction(tenant) as tx:
            run_id = add_run(tx, NewRun(flow_id, "hand", start_key=f"key-{new_id()}"))
            task_id = add_task(tx, NewTask("plan", flow_id, "1.0", run_id=run_id))
        assert task_id is not None
        with psycopg.connect(past_url) as connection:
            connection.execute(
                "INSERT INTO fcon.task_log_line (tenant_id, id, task_id, run_id, attempt, logged_at, level, logger,"
                " message, created_at, created_by)"
                " SELECT %(tenant)s, gen_random_uuid(), %(task)s, %(run)s, 1, %(at)s, 'INFO', 'shop.read', 'a line',"
                " %(at)s, 'system:test' FROM generate_series(1, %(count)s)",
                {"tenant": tenant.tenant_id, "task": task_id, "run": run_id, "at": day, "count": count},
            )
        return task_id

    return log


def log_lines(url: str, task_id: UUID) -> int:
    return rows(url, "SELECT count(*) FROM fcon.task_log_line WHERE task_id = %s", task_id)[0][0]


def test_task_log_lines_are_deleted_after_keep_logs(logged: Callable[[int], UUID], past_url: str, day: datetime):
    task_id = logged(3)

    retention_at(past_url, day + timedelta(days=31))

    assert log_lines(past_url, task_id) == 0


def test_task_log_lines_are_kept_before_keep_logs(logged: Callable[[int], UUID], past_url: str, day: datetime):
    task_id = logged(3)

    retention_at(past_url, day + timedelta(days=29))

    assert log_lines(past_url, task_id) == 3


def test_task_log_lines_are_deleted_in_batches_until_none_is_left(
    logged: Callable[[int], UUID], past_url: str, day: datetime
):
    task_id = logged(BATCH + 1)

    retention_at(past_url, day + timedelta(days=31))

    assert log_lines(past_url, task_id) == 0
