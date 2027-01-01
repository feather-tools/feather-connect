"""The leader's readiness check and its firings (events-and-readiness, design decisions 6 and 7; spec: events-and-readiness).

Each test records a package of its own: datasets of orders, a route, and the flow "report"
waiting for them (its catalog item's `ready`), reads data into them through the store as of a
fixed clock, and runs `check_readiness` in a leadership's term. The check reads every tenant's
flows that wait, so each test's flow leaves the code when it ends.
"""

import logging
import secrets
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from database_kit import free_the_scheduler
from psycopg.types.json import Jsonb

from fcon_sdk.core.partitions import Field, Scheme
from fcon_server.data.reading import start_read
from fcon_server.data.versions import Dataset
from fcon_server.engine.leader import Leadership, LostLeadershipError
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.events import readiness, readiness_facts
from fcon_server.events.inbox import Event, pushed_dataset, store_events
from fcon_server.events.readiness import check_readiness
from fcon_server.events.readiness_facts import FlowFacts, WaitingFlow, read_facts
from fcon_server.store.clock import FixedClock
from fcon_server.store.context import Context, bound
from fcon_server.store.ids import new_id
from fcon_server.store.tables import CATALOG_DEFINITION, CATALOG_ENTRY, OPERATOR_SETTING, PACKAGE_VERSION
from fcon_server.store.transaction import ConnectionSource, Store, Transaction

pytestmark = pytest.mark.database

# Tomorrow (UTC): the record blocks', the inbox's and the audit log's partitions are made ahead from today.
DAY = datetime.combine(datetime.now(UTC).date() + timedelta(days=1), time(), UTC)
NOW = DAY + timedelta(days=1, hours=6)  # the morning after the day
BY_SHOP_AND_DAY = Scheme((Field("shop", "value", "shop"), Field("day", "day", "ordered_at")))
BY_BUCKET = Scheme((Field("bucket", "bucket", buckets=4),))
SCHEDULER = Context(tenant_id="default", actor="system:scheduler", request_id="test-readiness")


def an_order(order_id: int, day: datetime = DAY, shop: int = 12) -> dict[str, object]:
    return {"order_id": order_id, "shop": shop, "ordered_at": (day + timedelta(hours=9)).isoformat()}


@dataclass(frozen=True)
class PeriodShown:
    starts_at: datetime
    split_value: str
    state: str
    waiting_for: list[str]
    firing: int
    tries: int
    run_id: UUID | None


@dataclass(frozen=True)
class RunShown:
    id: UUID
    start_key: str
    state: str
    slice: dict[str, str] | None


@dataclass(frozen=True)
class PlanShown:
    run_id: UUID
    state: str
    waiting_reason: str | None


@dataclass
class Shop:
    """A package of a test's own: datasets, a route, and the flow `report` waiting for its data."""

    store: Store
    tenant: Context
    clock: FixedClock
    package: str = field(default_factory=lambda: f"shop-{secrets.token_hex(3)}")
    ids: dict[str, UUID] = field(default_factory=dict[str, UUID])
    flow_id: UUID | None = None

    def name(self, local: str) -> str:
        return f"{self.package}.{local}"

    def record(self, ready: dict[str, Any], datasets: dict[str, dict[str, Any]], **flow: Any) -> None:
        """Records the datasets, the route `warehouse` of the first, and the flow `report` waiting with `ready`."""
        with self.store.transaction(self.tenant) as tx:
            version = tx.insert(PACKAGE_VERSION, {"package": self.package, "version": "1.0", "checksum": "0" * 64})
            for local, definition in datasets.items():
                self.ids[local] = self._entry(tx, "dataset", local, version["id"], definition)
            first = self.name(next(iter(datasets)))
            route = {"flow": self.name("report"), "dataset": first, "write_mode": "upsert"}
            self.ids["warehouse"] = self._entry(tx, "route", "warehouse", version["id"], route)
            ready = {"period": "day", "time_zone": "UTC", "split": None, "quiet": None} | ready
            definition = {"dataset": first, "settings": {}, "ready": ready} | flow
            self.flow_id = self._entry(tx, "flow", "report", version["id"], definition)

    def _entry(self, tx: Transaction, kind: str, local: str, version: object, definition: dict[str, Any]) -> UUID:
        name = self.name(local)
        entry = tx.insert(
            CATALOG_ENTRY,
            {"kind": kind, "name": name, "package": self.package, "package_version_id": version, "is_in_code": True},
        )
        values = {"package_version_id": version, "entry_id": entry["id"], "name": name, "definition": Jsonb(definition)}
        tx.insert(CATALOG_DEFINITION, values | {"definition": Jsonb({"name": name} | definition)})
        return UUID(str(entry["id"]))

    def set(self, local: str, setting: str, value: str) -> None:
        with self.store.transaction(self.tenant) as tx:
            tx.insert(
                OPERATOR_SETTING, {"entry_id": self.ids.get(local, self.flow_id), "setting": setting, "value": value}
            )

    def switch_on(self) -> None:
        with self.store.transaction(self.tenant) as tx:
            tx.insert(OPERATOR_SETTING, {"entry_id": self.flow_id, "setting": "on", "value": "on"})

    def read(
        self,
        local: str,
        *records: dict[str, object],
        scheme: Scheme = BY_SHOP_AND_DAY,
        closed_through: datetime | None = None,
    ) -> None:
        """A changes-only read of the records in one block, closing through `closed_through` when given, sealed as of the clock."""
        read = start_read(self.store, self.tenant, Dataset(self.ids[local], "order_id", scheme))
        read.add_block(list(records), closed_through=closed_through)
        read.seal()

    def periods(self) -> list[PeriodShown]:
        with self.store.transaction(self.tenant) as tx:
            return tx.fetch_all(
                PeriodShown,
                "SELECT starts_at, split_value, state, waiting_for, firing, tries, run_id FROM fcon.readiness_period"
                " WHERE tenant_id = %(tenant_id)s AND flow_id = %(flow_id)s ORDER BY starts_at, split_value",
                {"flow_id": self.flow_id},
            )

    def period(self, starts_at: datetime = DAY, split_value: str = "") -> PeriodShown:
        [found] = [each for each in self.periods() if (each.starts_at, each.split_value) == (starts_at, split_value)]
        return found

    def runs(self) -> list[RunShown]:
        with self.store.transaction(self.tenant) as tx:
            return tx.fetch_all(
                RunShown,
                "SELECT id, start_key, state, slice FROM fcon.run WHERE tenant_id = %(tenant_id)s"
                " AND flow_id = %(flow_id)s AND started_by = 'readiness' ORDER BY start_key",
                {"flow_id": self.flow_id},
            )

    def plans(self) -> list[PlanShown]:
        with self.store.transaction(self.tenant) as tx:
            return tx.fetch_all(
                PlanShown,
                # By the run's start key, its period first: the fixed clock gives every task the same time.
                "SELECT task.run_id, task.state, task.waiting_reason FROM fcon.task AS task"
                " JOIN fcon.run AS run ON run.tenant_id = %(tenant_id)s AND run.id = task.run_id"
                " WHERE task.tenant_id = %(tenant_id)s AND task.flow_id = %(flow_id)s AND task.kind = 'plan'"
                " ORDER BY run.start_key",
                {"flow_id": self.flow_id},
            )


ORDERS_READ_WHOLE = {"key": "order_id", "change": {"kind": "full"}, "settings": {"readiness-interval": "0s"}}


def waiting_for(*names: str, route: str | None = None) -> list[dict[str, str | None]]:
    return [{"dataset": name, "route": route} for name in names]


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(NOW)


@pytest.fixture
def timed_store(store_source: ConnectionSource, clock: FixedClock) -> Store:
    return Store(store_source, clock, new_id)


@pytest.fixture
def term(database_url: str, clock: FixedClock) -> Iterator[int]:
    free_the_scheduler(database_url)
    leadership = Leadership(database_url, "test-readiness:1", clock)
    held = leadership.hold()
    assert held is not None
    yield held
    leadership.step_down()


@pytest.fixture
def shops(timed_store: Store, clock: FixedClock, database_url: str) -> Iterator[Callable[[Context], Shop]]:
    """A maker of shops in a tenant; each one's entries leave the code when the test ends."""
    made: list[Shop] = []

    def make(context: Context) -> Shop:
        shop = Shop(timed_store, context, clock)
        made.append(shop)
        return shop

    yield make
    with psycopg.connect(database_url) as connection:
        for shop in made:
            connection.execute("UPDATE fcon.catalog_entry SET is_in_code = false WHERE package = %s", (shop.package,))


@pytest.fixture
def shop(shops: Callable[[Context], Shop], tenant: Context) -> Shop:
    return shops(tenant)


@pytest.fixture
def check(timed_store: Store, term: int) -> Callable[[], None]:
    return lambda: check_readiness(timed_store, SCHEDULER, term)


def report_waiting_for_orders(shop: Shop, **ready: Any) -> None:
    shop.record({"datasets": waiting_for(shop.name("orders"))} | ready, {"orders": ORDERS_READ_WHOLE})


# -- waiting and firing ------------------------------------------------------------------------------


def test_a_period_whose_data_is_not_in_waits_for_the_dataset(shop: Shop, check: Callable[[], None]):
    lines = shop.name("order-lines")
    shop.record({"datasets": waiting_for(shop.name("orders"), lines)}, {"orders": ORDERS_READ_WHOLE})
    shop.switch_on()
    shop.read("orders", an_order(1001))

    check()

    assert (shop.period().state, shop.period().waiting_for, shop.runs()) == ("waiting", [lines], [])


def test_a_period_made_by_the_check_has_no_audit_record(shop: Shop, check: Callable[[], None]):
    report_waiting_for_orders(shop)
    shop.read("orders", an_order(1001))

    check()

    with shop.store.transaction(shop.tenant) as tx:
        audited = tx.fetch_all(
            PlanShown,
            "SELECT NULL::uuid AS run_id, action AS state, NULL AS waiting_reason FROM fcon.audit"
            " WHERE tenant_id = %(tenant_id)s AND table_name = 'fcon.readiness_period'",
        )
    assert audited == []


def test_a_period_with_its_data_in_starts_the_flow_once(shop: Shop, check: Callable[[], None]):
    report_waiting_for_orders(shop)
    shop.switch_on()
    shop.read("orders", an_order(1001))

    check()

    [run] = shop.runs()
    assert (shop.period().state, run.start_key, run.state) == ("fired", f"{DAY.isoformat()}||1|0", "queued")


def test_a_firing_adds_its_runs_plan_task(shop: Shop, check: Callable[[], None]):
    report_waiting_for_orders(shop)
    shop.switch_on()
    shop.read("orders", an_order(1001))

    check()

    [run] = shop.runs()
    assert shop.plans() == [PlanShown(run.id, "queued", None)]


def test_a_period_fired_is_never_fired_again_by_a_later_check(shop: Shop, check: Callable[[], None]):
    report_waiting_for_orders(shop)
    shop.switch_on()
    shop.read("orders", an_order(1001))

    check()
    check()

    assert len(shop.runs()) == 1


def test_two_checks_at_once_fire_a_period_exactly_once(shop: Shop, timed_store: Store, term: int):
    report_waiting_for_orders(shop)
    shop.switch_on()
    shop.read("orders", an_order(1001))
    errors: list[BaseException] = []

    def run() -> None:
        try:
            check_readiness(timed_store, SCHEDULER, term)
        except BaseException as err:  # noqa: BLE001 - kept for the assertion below
            errors.append(err)

    threads = [threading.Thread(target=run) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert (errors, len(shop.runs()), shop.period().state) == ([], 1, "fired")


def test_a_period_whose_run_key_is_taken_already_is_left_for_the_next_check(
    shop: Shop, check: Callable[[], None], caplog: pytest.LogCaptureFixture
):
    report_waiting_for_orders(shop)
    shop.switch_on()
    shop.read("orders", an_order(1001))
    with shop.store.transaction(shop.tenant) as tx:
        add_run(tx, NewRun(shop.flow_id or new_id(), "readiness", start_key=f"{DAY.isoformat()}||1|0"))

    with caplog.at_level(logging.INFO, logger="fcon.readiness"):
        check()

    assert shop.periods() == []
    assert "changed while checked" in caplog.text


def test_a_period_changed_while_checked_is_left_for_the_next_check(
    shop: Shop, check: Callable[[], None], database_url: str, monkeypatch: pytest.MonkeyPatch
):
    """Another server's move, or an operator's close, between the check's read and its write."""
    report_waiting_for_orders(shop)
    shop.read("orders", an_order(1001))
    check()
    shop.switch_on()

    def read_then_moved(tx: Transaction, flow: WaitingFlow, now: datetime) -> FlowFacts:
        facts = read_facts(tx, flow, now)
        with psycopg.connect(database_url) as connection:
            connection.execute("UPDATE fcon.readiness_period SET row_version = row_version + 1 WHERE flow_id = %s",
                               (shop.flow_id,))  # fmt: skip
        return facts

    monkeypatch.setattr(readiness, "read_facts", read_then_moved)

    check()

    assert (shop.period().state, shop.runs()) == ("waiting", [])


def test_a_period_another_check_made_meanwhile_is_left_to_it(
    shop: Shop, check: Callable[[], None], caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
):
    """A whole other check runs between this check's read, which finds no period, and its write."""
    report_waiting_for_orders(shop)
    shop.switch_on()
    shop.read("orders", an_order(1001))

    def read_then_checked_by_another(tx: Transaction, flow: WaitingFlow, now: datetime) -> FlowFacts:
        facts = read_facts(tx, flow, now)
        # Only once this flow is read: the scan also gives flows other tests left in the code.
        if flow.flow_id == shop.flow_id:
            monkeypatch.setattr(readiness, "read_facts", read_facts)
            check()
        return facts

    monkeypatch.setattr(readiness, "read_facts", read_then_checked_by_another)

    with caplog.at_level(logging.INFO, logger="fcon.readiness"):
        check()

    assert (len(shop.runs()), shop.period().state) == (1, "fired")
    assert "changed while checked" in caplog.text


def test_a_flow_switched_off_after_its_facts_were_read_is_not_fired(
    shop: Shop, check: Callable[[], None], database_url: str, monkeypatch: pytest.MonkeyPatch
):
    report_waiting_for_orders(shop)
    shop.switch_on()
    shop.read("orders", an_order(1001))

    def read_then_switched_off(tx: Transaction, flow: WaitingFlow, now: datetime) -> FlowFacts:
        facts = read_facts(tx, flow, now)
        with psycopg.connect(database_url) as connection:
            connection.execute("UPDATE fcon.operator_setting SET value = 'off' WHERE entry_id = %s AND setting = 'on'",
                               (shop.flow_id,))  # fmt: skip
        return facts

    monkeypatch.setattr(readiness, "read_facts", read_then_switched_off)

    check()

    assert shop.runs() == []


class ScanCounted(list[Any]):
    """A list that counts how many times it is scanned."""

    scans = 0

    def __iter__(self) -> Iterator[Any]:
        ScanCounted.scans += 1
        return super().__iter__()


def test_a_check_scans_the_slices_a_fixed_number_of_times_however_many_periods(
    shop: Shop, check: Callable[[], None], monkeypatch: pytest.MonkeyPatch
):
    """Not once per period and split value: a year of slices would take the tick for ever (adversarial B10)."""
    report_waiting_for_orders(shop)
    shop.read("orders", *(an_order(1000 + day, DAY - timedelta(days=day)) for day in range(6)))

    def read_then_counted(tx: Transaction, flow: WaitingFlow, now: datetime) -> FlowFacts:
        facts = read_facts(tx, flow, now)
        if flow.flow_id == shop.flow_id:  # a check visits every tenant's flows, those earlier tests left too
            facts.slices = ScanCounted(facts.slices)
        return facts

    monkeypatch.setattr(readiness, "read_facts", read_then_counted)
    ScanCounted.scans = 0

    check()

    assert (len(shop.periods()), ScanCounted.scans) == (6, 2)


def test_a_check_in_a_term_that_has_passed_writes_nothing(shop: Shop, timed_store: Store, term: int, database_url: str):
    report_waiting_for_orders(shop)
    shop.switch_on()
    shop.read("orders", an_order(1001))
    with psycopg.connect(database_url, autocommit=True) as connection:
        connection.execute("UPDATE fcon.scheduler_leader SET term = term + 1")

    with pytest.raises(LostLeadershipError):
        check_readiness(timed_store, SCHEDULER, term)

    assert (shop.periods(), shop.runs()) == ([], [])


def test_a_period_of_a_switched_off_flow_waits_saying_so(shop: Shop, check: Callable[[], None]):
    report_waiting_for_orders(shop)
    shop.read("orders", an_order(1001))

    check()

    assert (shop.period().state, shop.period().waiting_for, shop.runs()) == ("waiting", ["flow switched off"], [])


def test_a_period_of_a_paused_flow_waits_until_the_pause_ends(shop: Shop, check: Callable[[], None], clock: FixedClock):
    """A flow's timed pause holds its periods back as its schedule's starts are (adversarial B6)."""
    report_waiting_for_orders(shop)
    shop.switch_on()
    until = (NOW + timedelta(hours=2)).isoformat(timespec="seconds")
    shop.set("report", "paused-until", until)
    shop.read("orders", an_order(1001))

    check()
    paused = (shop.period().state, shop.period().waiting_for, shop.runs())
    clock.at += timedelta(hours=2)
    check()

    assert paused == ("waiting", [f"flow paused until {until}"], [])
    assert shop.period().state == "fired"


def test_a_second_ready_period_waits_for_the_readiness_interval(shop: Shop, check: Callable[[], None]):
    report_waiting_for_orders(shop)
    shop.switch_on()
    shop.set("orders", "readiness-interval", "1h")
    shop.read("orders", an_order(1001, DAY - timedelta(days=1)), an_order(1002))

    check()

    shown = [(each.state, each.waiting_for) for each in shop.periods()]
    assert shown == [("fired", []), ("ready", ["the readiness interval of 1h"])]


def test_a_period_whose_run_failed_fires_again_with_a_new_try(shop: Shop, check: Callable[[], None]):
    report_waiting_for_orders(shop)
    shop.switch_on()
    shop.read("orders", an_order(1001))
    check()
    [first] = shop.runs()
    with shop.store.transaction(shop.tenant) as tx:
        tx.execute(
            "UPDATE fcon.run SET state = 'failed' WHERE tenant_id = %(tenant_id)s AND id = %(id)s", {"id": first.id}
        )

    check()
    check()

    assert [run.start_key for run in shop.runs()] == [f"{DAY.isoformat()}||1|0", f"{DAY.isoformat()}||1|1"]


def test_a_period_never_fired_takes_its_turn_before_one_whose_run_failed(
    shop: Shop, check: Callable[[], None], clock: FixedClock
):
    """A period whose run keeps failing never holds the others back for ever (adversarial A6)."""
    report_waiting_for_orders(shop)
    shop.switch_on()
    shop.set("orders", "readiness-interval", "1h")
    shop.read("orders", an_order(1001, DAY - timedelta(days=1)), an_order(1002))
    check()
    [first] = shop.runs()
    with shop.store.transaction(shop.tenant) as tx:
        tx.execute(
            "UPDATE fcon.run SET state = 'failed' WHERE tenant_id = %(tenant_id)s AND id = %(id)s", {"id": first.id}
        )
    check()  # the failed period is ready again, both held by the interval
    clock.at += timedelta(hours=1)

    check()

    before = (DAY - timedelta(days=1)).isoformat()
    assert [run.start_key for run in shop.runs()] == [f"{before}||1|0", f"{DAY.isoformat()}||1|0"]


def fail_runs(shop: Shop) -> None:
    with shop.store.transaction(shop.tenant) as tx:
        tx.execute(
            "UPDATE fcon.run SET state = 'failed' WHERE tenant_id = %(tenant_id)s AND flow_id = %(flow_id)s",
            {"flow_id": shop.flow_id},
        )


def test_of_two_periods_whose_runs_keep_failing_the_one_fired_longest_ago_goes_first(
    shop: Shop, check: Callable[[], None], clock: FixedClock
):
    """One failing period never starves another that fails too (adversarial B1)."""
    report_waiting_for_orders(shop)
    shop.switch_on()
    shop.set("orders", "readiness-interval", "1h")
    shop.read("orders", an_order(1001, DAY - timedelta(days=1)), an_order(1002))
    check()  # the day before fires
    for _ in range(2):  # the day fires, then the day before again: the day's failure is now the older
        fail_runs(shop)
        check()
        clock.at += timedelta(hours=1)
        check()
    fail_runs(shop)
    check()
    clock.at += timedelta(hours=1)

    check()

    before, day = (DAY - timedelta(days=1)).isoformat(), DAY.isoformat()
    fired = [run.start_key for run in shop.runs()]
    assert sorted(fired) == sorted([f"{before}||1|0", f"{day}||1|0", f"{before}||1|1", f"{day}||1|1"])


def test_a_firing_queues_behind_a_run_of_the_flow_still_going(shop: Shop, check: Callable[[], None]):
    report_waiting_for_orders(shop)
    shop.switch_on()
    shop.read("orders", an_order(1001, DAY - timedelta(days=1)), an_order(1002))

    check()

    assert [plan.waiting_reason for plan in shop.plans()] == [None, "predecessor"]


def test_a_firing_waits_for_a_run_by_hand_being_started_and_queues_behind_it(
    shop: Shop, timed_store: Store, check: Callable[[], None]
):
    report_waiting_for_orders(shop)
    shop.read("orders", an_order(1001))
    check()  # the period's row made, waiting while its flow is off
    shop.switch_on()
    locked, release = threading.Event(), threading.Event()

    def start_by_hand() -> None:  # as `dashboard.actions.run_now` does: the flow locked, then its run added
        with timed_store.transaction(shop.tenant) as tx:
            tx.execute(
                "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(id)s FOR UPDATE",
                {"id": shop.flow_id},
            )
            add_run(tx, NewRun(cast(UUID, shop.flow_id), "hand", start_key="by-hand"))
            locked.set()
            release.wait(timeout=10)

    by_hand = threading.Thread(target=start_by_hand)
    by_hand.start()
    locked.wait(timeout=10)
    checking = threading.Thread(target=check)
    checking.start()
    checking.join(timeout=1)  # a firing that does not wait for the flow's lock is done by now
    release.set()
    by_hand.join()
    checking.join()

    assert [plan.waiting_reason for plan in shop.plans()] == ["predecessor"]


# -- late data -------------------------------------------------------------------------------------


def fired_then_late(shop: Shop, check: Callable[[], None], late_data: str) -> None:
    report_waiting_for_orders(shop)
    shop.switch_on()
    shop.set("orders", "late-data", late_data)
    shop.read("orders", an_order(1001))
    check()
    with shop.store.transaction(shop.tenant) as tx:  # late data is decided once the firing's run succeeded
        tx.execute("UPDATE fcon.run SET state = 'succeeded' WHERE tenant_id = %(tenant_id)s AND flow_id = %(id)s",
                   {"id": shop.flow_id})  # fmt: skip
    shop.clock.at = NOW + timedelta(hours=1)
    shop.read("orders", an_order(1004))
    check()


def test_late_data_while_the_firings_run_is_going_keeps_its_retry_when_that_run_fails(
    shop: Shop, check: Callable[[], None]
):
    report_waiting_for_orders(shop)
    shop.switch_on()
    shop.set("orders", "late-data", "warn")
    shop.read("orders", an_order(1001))
    check()
    shop.clock.at = NOW + timedelta(hours=1)
    shop.read("orders", an_order(1004))
    check()
    [first] = shop.runs()
    with shop.store.transaction(shop.tenant) as tx:
        tx.execute("UPDATE fcon.run SET state = 'failed' WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
                   {"id": first.id})  # fmt: skip

    check()
    check()

    assert [run.start_key for run in shop.runs()] == [f"{DAY.isoformat()}||1|0", f"{DAY.isoformat()}||1|1"]


def test_late_data_to_run_again_fires_the_period_once_more(shop: Shop, check: Callable[[], None]):
    fired_then_late(shop, check, "run-again")

    check()

    assert [run.start_key.split("|")[2] for run in shop.runs()] == ["1", "2"]


def test_late_data_never_fires_a_period_a_third_time(shop: Shop, check: Callable[[], None]):
    fired_then_late(shop, check, "run-again")
    check()
    shop.clock.at = NOW + timedelta(hours=2)
    shop.read("orders", an_order(1004) | {"status": "shipped"})

    check()
    check()

    assert (len(shop.runs()), shop.period().state) == (2, "fired")


def test_late_data_to_warn_about_is_logged(shop: Shop, check: Callable[[], None], caplog: pytest.LogCaptureFixture):
    with caplog.at_level(logging.WARNING, logger="fcon.readiness"):
        fired_then_late(shop, check, "warn")

    assert (shop.period().state, len(shop.runs())) == ("warned", 1)
    assert "has late data" in caplog.text


def test_late_data_to_ignore_leaves_the_period_ignored(shop: Shop, check: Callable[[], None]):
    fired_then_late(shop, check, "ignore")

    assert (shop.period().state, len(shop.runs())) == ("ignored", 1)


# -- split values, routes, datasets read in other ways ------------------------------------------------


def test_each_split_value_fires_on_its_own(shop: Shop, check: Callable[[], None]):
    report_waiting_for_orders(shop, split="shop")
    shop.switch_on()
    shop.read("orders", an_order(1001, DAY - timedelta(days=1), shop=13), an_order(1002, shop=12))

    check()

    shown = {(each.starts_at, each.split_value): each.state for each in shop.periods()}
    before = DAY - timedelta(days=1)
    assert shown == {(before, "12"): "waiting", (before, "13"): "fired", (DAY, "12"): "fired", (DAY, "13"): "waiting"}


def test_a_flow_over_a_table_split_by_its_field_runs_the_values_slice(shop: Shop, check: Callable[[], None]):
    datasets = {"orders": ORDERS_READ_WHOLE}
    slices = [{"values": {"shop": "12"}, "schedule": None}]
    shop.record({"datasets": waiting_for(shop.name("orders")), "split": "shop"}, datasets, slices=slices)
    shop.switch_on()
    shop.read("orders", an_order(1001, shop=12))

    check()

    assert [run.slice for run in shop.runs()] == [{"shop": "12"}]


def test_a_split_value_not_a_row_of_the_flows_table_waits_saying_so(shop: Shop, check: Callable[[], None]):
    datasets = {"orders": ORDERS_READ_WHOLE}
    slices = [{"values": {"shop": "12"}, "schedule": None}]
    shop.record({"datasets": waiting_for(shop.name("orders")), "split": "shop"}, datasets, slices=slices)
    shop.switch_on()
    shop.read("orders", an_order(1001, shop=13))

    check()

    shown = (shop.period(DAY, "13").waiting_for, shop.runs())
    assert shown == (["shop 13 to be a row of the flow's table of slices"], [])


def test_a_closed_period_whose_split_value_is_not_a_row_of_the_flows_table_still_waits(
    shop: Shop, check: Callable[[], None]
):
    """Closing waives the data, not the run's slice: such a run could only fail (adversarial A16)."""
    datasets = {"orders": ORDERS_READ_WHOLE}
    slices = [{"values": {"shop": "12"}, "schedule": None}]
    shop.record({"datasets": waiting_for(shop.name("orders")), "split": "shop"}, datasets, slices=slices)
    shop.switch_on()
    shop.read("orders", an_order(1001, shop=13))
    check()
    with shop.store.transaction(shop.tenant) as tx:
        tx.execute("UPDATE fcon.readiness_period SET is_closed = true WHERE tenant_id = %(tenant_id)s")

    check()

    shown = (shop.period(DAY, "13").waiting_for, shop.runs())
    assert shown == (["shop 13 to be a row of the flow's table of slices"], [])


def test_a_dataset_named_with_a_route_waits_until_its_deliveries_are_applied(shop: Shop, check: Callable[[], None]):
    route = shop.name("warehouse")
    shop.record({"datasets": waiting_for(shop.name("orders"), route=route)}, {"orders": ORDERS_READ_WHOLE})
    shop.switch_on()
    shop.read("orders", an_order(1001))

    check()
    waited = shop.period().waiting_for
    with shop.store.transaction(shop.tenant) as tx:
        tx.execute("UPDATE fcon.delivery SET state = 'applied' WHERE tenant_id = %(tenant_id)s")
    check()

    assert (waited, shop.period().state) == ([f"{shop.name('orders')} to reach {route}"], "fired")


def test_a_dataset_named_with_a_route_not_in_the_catalog_waits_naming_it(shop: Shop, check: Callable[[], None]):
    route = shop.name("wherehouse")
    shop.record({"datasets": waiting_for(shop.name("orders"), route=route)}, {"orders": ORDERS_READ_WHOLE})
    shop.switch_on()
    shop.read("orders", an_order(1001))

    check()

    assert (shop.period().state, shop.period().waiting_for) == ("waiting", [f"{shop.name('orders')} to reach {route}"])


def test_a_dataset_named_with_a_switched_off_route_waits_naming_it(shop: Shop, check: Callable[[], None]):
    route = shop.name("warehouse")
    shop.record({"datasets": waiting_for(shop.name("orders"), route=route)}, {"orders": ORDERS_READ_WHOLE})
    shop.switch_on()
    shop.set("warehouse", "on", "off")
    shop.read("orders", an_order(1001))  # no delivery made: the route is off

    check()

    assert (shop.period().state, shop.period().waiting_for) == ("waiting", [f"{shop.name('orders')} to reach {route}"])


def test_a_dataset_named_with_a_route_no_longer_in_the_code_waits_naming_it(
    shop: Shop, check: Callable[[], None], database_url: str
):
    route = shop.name("warehouse")
    shop.record({"datasets": waiting_for(shop.name("orders"), route=route)}, {"orders": ORDERS_READ_WHOLE})
    shop.switch_on()
    with psycopg.connect(database_url) as connection:
        connection.execute("UPDATE fcon.catalog_entry SET is_in_code = false WHERE id = %s", (shop.ids["warehouse"],))
    shop.read("orders", an_order(1001))

    check()

    assert (shop.period().state, shop.period().waiting_for) == ("waiting", [f"{shop.name('orders')} to reach {route}"])


def test_a_dataset_named_with_a_route_of_another_dataset_waits_naming_it(shop: Shop, check: Callable[[], None]):
    route, lines = shop.name("warehouse"), shop.name("order-lines")
    datasets = {"orders": ORDERS_READ_WHOLE, "order-lines": ORDERS_READ_WHOLE}
    shop.record({"datasets": waiting_for(lines, route=route)}, datasets)
    shop.switch_on()
    shop.read("order-lines", an_order(1001))

    check()

    assert (shop.period().state, shop.period().waiting_for) == ("waiting", [f"{lines} to reach {route}"])


def test_a_dataset_read_by_change_stamp_is_through_after_its_look_back(shop: Shop, check: Callable[[], None]):
    by_stamp = {"key": "order_id", "change": {"kind": "cursor"}, "settings": {"look-back": "1h"}}
    shop.record({"datasets": waiting_for(shop.name("orders"))}, {"orders": by_stamp})
    shop.switch_on()
    shop.clock.at = DAY + timedelta(days=1, minutes=30)
    shop.read("orders", an_order(1001), scheme=Scheme())
    check()
    waited = shop.period().state
    shop.clock.at = DAY + timedelta(days=1, hours=1)
    shop.read("orders", an_order(1002), scheme=Scheme())

    check()

    assert (waited, shop.period().state) == ("waiting", "fired")


def by_change_stamp_read_during_the_day(shop: Shop, closed_through: datetime) -> None:
    """The report waits for orders by change stamp, read in the evening of the day from a source closing through a time."""
    by_stamp = {
        "key": "order_id",
        "change": {"kind": "cursor"},
        "settings": {"look-back": "1h", "readiness-interval": "0s"},
    }
    shop.record({"datasets": waiting_for(shop.name("orders"))}, {"orders": by_stamp})
    shop.switch_on()
    shop.clock.at = DAY + timedelta(hours=20)
    shop.read("orders", an_order(1001), scheme=Scheme(), closed_through=closed_through)


def test_a_dataset_whose_source_closed_the_day_starts_the_flow(shop: Shop, check: Callable[[], None]):
    by_change_stamp_read_during_the_day(shop, closed_through=DAY + timedelta(days=1))

    check()

    assert shop.period().state == "fired"


def test_a_dataset_whose_source_closed_through_noon_leaves_the_day_waiting(shop: Shop, check: Callable[[], None]):
    by_change_stamp_read_during_the_day(shop, closed_through=DAY + timedelta(hours=12))

    check()

    assert (shop.period().state, shop.period().waiting_for) == ("waiting", [shop.name("orders")])


def test_a_row_of_a_table_read_by_change_stamp_waits_for_its_own_read(shop: Shop, check: Callable[[], None]):
    table = {"field": "shop", "rows": [{"name": "12", "source": None}, {"name": "13", "source": None}]}
    by_row = {
        "key": "order_id",
        "change": {"kind": "cursor"},
        "settings": {"readiness-interval": "0s"},
        "slices": table,
    }
    shop.record({"datasets": waiting_for(shop.name("orders")), "split": "shop"}, {"orders": by_row})
    shop.switch_on()
    by_shop = Scheme((Field("shop", "value", "shop"),))
    shop.clock.at = DAY + timedelta(hours=10)
    shop.read("orders", an_order(1001, shop=13), scheme=by_shop)  # shop 13 last read during the day
    shop.clock.at = NOW
    shop.read("orders", an_order(1002, shop=12), scheme=by_shop)  # only shop 12 read after it

    check()

    assert shop.period(DAY, "13").state == "waiting"


def test_a_row_taken_out_of_a_table_read_by_change_stamp_is_no_longer_waited_for(shop: Shop, check: Callable[[], None]):
    table = {"field": "shop", "rows": [{"name": "12", "source": None}]}  # shop 13 was a row, and was taken out
    by_row = {
        "key": "order_id",
        "change": {"kind": "cursor"},
        "settings": {"readiness-interval": "0s"},
        "slices": table,
    }
    shop.record({"datasets": waiting_for(shop.name("orders"))}, {"orders": by_row})
    shop.switch_on()
    by_shop = Scheme((Field("shop", "value", "shop"),))
    shop.clock.at = DAY + timedelta(hours=10)
    shop.read("orders", an_order(1001, shop=13), scheme=by_shop)
    shop.clock.at = NOW
    shop.read("orders", an_order(1002, shop=12), scheme=by_shop)

    check()

    assert shop.period(DAY).state == "fired"


def test_a_row_of_a_table_never_read_yet_is_waited_for(shop: Shop, check: Callable[[], None]):
    table = {"field": "shop", "rows": [{"name": "12", "source": None}, {"name": "13", "source": None}]}
    by_row = {
        "key": "order_id",
        "change": {"kind": "cursor"},
        "settings": {"readiness-interval": "0s"},
        "slices": table,
    }
    shop.record({"datasets": waiting_for(shop.name("orders"))}, {"orders": by_row})
    shop.switch_on()
    shop.read("orders", an_order(1002, shop=12), scheme=Scheme((Field("shop", "value", "shop"),)))  # shop 13 not yet

    check()

    assert shop.period(DAY).waiting_for == [shop.name("orders")]


def test_a_dataset_not_in_the_catalog_is_waited_for_by_its_name(shop: Shop, check: Callable[[], None]):
    report_waiting_for_orders(shop)
    with shop.store.transaction(shop.tenant) as tx:
        tx.execute(
            "UPDATE fcon.catalog_definition SET definition = jsonb_set(definition, '{ready,datasets}', %(datasets)s)"
            " WHERE tenant_id = %(tenant_id)s AND entry_id = %(id)s",
            {"id": shop.flow_id, "datasets": Jsonb(waiting_for(shop.name("orders"), "elsewhere.gone"))},
        )
    shop.read("orders", an_order(1001))
    shop.switch_on()

    check()

    assert shop.period().waiting_for == ["elsewhere.gone"]


# -- pushed data ------------------------------------------------------------------------------------


def pushed_report(shop: Shop, quiet: str) -> None:
    pushed = {"key": "order_id", "change": {"kind": "events"}, "event_kind": "full", "settings": {}}
    pushed |= {"partition": [vars(each) for each in BY_BUCKET.fields], "time_zone": "UTC"}
    shop.record({"datasets": waiting_for(shop.name("orders")), "period": "hour", "quiet": quiet}, {"orders": pushed})
    shop.switch_on()
    with shop.store.transaction(shop.tenant) as tx:
        dataset = pushed_dataset(tx, shop.name("orders"))
        store_events(
            tx, dataset, [Event("evt-1", record={"order_id": 1001}, time=DAY + timedelta(hours=9, minutes=30))]
        )


def events_done(shop: Shop) -> None:
    with shop.store.transaction(shop.tenant) as tx:
        tx.execute("UPDATE fcon.inbox_event SET state = 'done' WHERE tenant_id = %(tenant_id)s")


def test_pushed_data_is_in_once_no_event_came_for_the_quiet_time(shop: Shop, check: Callable[[], None]):
    pushed_report(shop, quiet="10s")
    events_done(shop)
    shop.clock.at = NOW + timedelta(seconds=10)

    check()

    assert shop.period(DAY + timedelta(hours=9)).state == "fired"


def test_pushed_data_waits_while_its_event_waits(shop: Shop, check: Callable[[], None]):
    pushed_report(shop, quiet="10s")
    shop.clock.at = NOW + timedelta(seconds=10)

    check()

    assert shop.period(DAY + timedelta(hours=9)).waiting_for == [shop.name("orders")]


class SealedMidRead:
    """A transaction whose first read of the events or the open deliveries is followed by a seal committing elsewhere.

    The seal marks the tenant's events done and makes its deliveries waiting, in one commit, as an
    event seal does (review D16).
    """

    def __init__(self, tx: Transaction, database_url: str, tenant_id: str) -> None:
        self._tx = tx
        self._database_url = database_url
        self._tenant = {"tenant_id": tenant_id}
        self._sealed = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._tx, name)

    def fetch_all(self, row: type[Any], query: Any, params: Any = None) -> list[Any]:
        found = self._tx.fetch_all(row, query, params)
        if query in (readiness_facts._EVENTS, readiness_facts._OPEN_DELIVERIES) and not self._sealed:  # pyright: ignore[reportPrivateUsage]
            self._sealed = True
            with psycopg.connect(self._database_url) as connection:
                connection.execute("UPDATE fcon.inbox_event SET state = 'done' WHERE tenant_id = %(tenant_id)s",
                                   self._tenant)  # fmt: skip
                connection.execute("UPDATE fcon.delivery SET state = 'waiting' WHERE tenant_id = %(tenant_id)s",
                                   self._tenant)  # fmt: skip
        return found


def test_a_seal_committing_while_the_facts_are_read_never_fires_a_period_its_route_has_not_caught_up(
    shop: Shop, check: Callable[[], None], database_url: str, monkeypatch: pytest.MonkeyPatch
):
    pushed = {"key": "order_id", "change": {"kind": "events"}, "event_kind": "full", "settings": {}}
    pushed |= {"partition": [vars(each) for each in BY_BUCKET.fields], "time_zone": "UTC"}
    ready = {
        "datasets": waiting_for(shop.name("orders"), route=shop.name("warehouse")),
        "period": "hour",
        "quiet": "10s",
    }
    shop.record(ready, {"orders": pushed})
    shop.switch_on()
    shop.read("orders", {"order_id": 1001}, scheme=BY_BUCKET)  # a delivery to the route, applied below
    with shop.store.transaction(shop.tenant) as tx:
        tx.execute("UPDATE fcon.delivery SET state = 'applied' WHERE tenant_id = %(tenant_id)s")
        event = Event("evt-1", record={"order_id": 1001}, time=DAY + timedelta(hours=9, minutes=30))
        store_events(tx, pushed_dataset(tx, shop.name("orders")), [event])
    shop.clock.at = NOW + timedelta(seconds=10)

    def read_while_sealed(tx: Transaction, flow: WaitingFlow, now: datetime) -> FlowFacts:
        return read_facts(cast(Transaction, SealedMidRead(tx, database_url, flow.tenant_id)), flow, now)

    monkeypatch.setattr(readiness, "read_facts", read_while_sealed)

    check()

    assert shop.period(DAY + timedelta(hours=9)).state == "waiting"


class ClosedAfterTheDeliveries:
    """A transaction whose read of the open deliveries (or of `after`) is followed by a seal committing elsewhere.

    The seal closes the dataset through `closed_through` and makes its deliveries waiting, in one
    commit, as a seal of a read saying the source closed does.
    """

    def __init__(
        self, tx: Transaction, database_url: str, dataset_id: UUID, closed_through: datetime, after: str | None = None
    ) -> None:
        self._tx = tx
        self._database_url = database_url
        self._row = {"tenant_id": tx.tenant_id, "dataset_id": dataset_id, "closed_through": closed_through}
        self._after = after or readiness_facts._OPEN_DELIVERIES  # pyright: ignore[reportPrivateUsage]
        self._done = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._tx, name)

    def fetch_all(self, row: type[Any], query: Any, params: Any = None) -> list[Any]:
        found = self._tx.fetch_all(row, query, params)
        if query == self._after and not self._done:
            self._done = True
            with psycopg.connect(self._database_url) as connection:
                connection.execute(
                    "INSERT INTO fcon.dataset_closure (tenant_id, dataset_id, closed_through, created_at, created_by,"
                    " updated_at, updated_by, row_version) VALUES (%(tenant_id)s, %(dataset_id)s, %(closed_through)s,"
                    " now(), 'system:test', now(), 'system:test', 1)"
                    " ON CONFLICT (tenant_id, dataset_id) DO UPDATE SET closed_through = excluded.closed_through",
                    self._row,
                )
                connection.execute("UPDATE fcon.delivery SET state = 'waiting' WHERE tenant_id = %(tenant_id)s",
                                   self._row)  # fmt: skip
        return found


def test_a_closure_committing_while_the_facts_are_read_never_fires_a_period_its_route_has_not_caught_up(
    shop: Shop, check: Callable[[], None], database_url: str, monkeypatch: pytest.MonkeyPatch
):
    by_stamp = {"key": "order_id", "change": {"kind": "cursor"}, "settings": {"readiness-interval": "0s"}}
    shop.record({"datasets": waiting_for(shop.name("orders"), route=shop.name("warehouse"))}, {"orders": by_stamp})
    shop.switch_on()
    shop.clock.at = DAY + timedelta(hours=20)
    shop.read("orders", an_order(1001), scheme=Scheme())  # a delivery to the route, applied below
    with shop.store.transaction(shop.tenant) as tx:
        tx.execute("UPDATE fcon.delivery SET state = 'applied' WHERE tenant_id = %(tenant_id)s")
    dataset_id = shop.ids["orders"]

    def read_while_closed(tx: Transaction, flow: WaitingFlow, now: datetime) -> FlowFacts:
        closing = ClosedAfterTheDeliveries(tx, database_url, dataset_id, DAY + timedelta(days=1))
        return read_facts(cast(Transaction, closing), flow, now)

    monkeypatch.setattr(readiness, "read_facts", read_while_closed)

    check()

    assert shop.period().state == "waiting"


def test_a_closure_committing_after_the_slices_were_read_waits_for_the_next_check(
    shop: Shop, check: Callable[[], None], database_url: str, monkeypatch: pytest.MonkeyPatch
):
    by_change_stamp_read_during_the_day(shop, closed_through=DAY)  # closed through the day's start only
    dataset_id = shop.ids["orders"]
    slices = readiness_facts._SLICES  # pyright: ignore[reportPrivateUsage]

    def read_while_closed(tx: Transaction, flow: WaitingFlow, now: datetime) -> FlowFacts:
        closing = ClosedAfterTheDeliveries(tx, database_url, dataset_id, DAY + timedelta(days=1), after=slices)
        return read_facts(cast(Transaction, closing), flow, now)

    monkeypatch.setattr(readiness, "read_facts", read_while_closed)

    check()

    assert shop.period().state == "waiting"


# -- what a check leaves alone ----------------------------------------------------------------------------


def test_another_tenants_data_never_makes_a_tenants_period(
    shops: Callable[[Context], Shop], tenant: Context, new_tenant: Callable[[], Context], check: Callable[[], None]
):
    mine, theirs = shops(tenant), shops(new_tenant())
    theirs.package = mine.package
    report_waiting_for_orders(mine)
    report_waiting_for_orders(theirs)
    mine.read("orders", an_order(1001, DAY - timedelta(days=1)))
    theirs.read("orders", an_order(1001))

    check()

    assert [each.starts_at for each in mine.periods()] == [DAY - timedelta(days=1)]


def test_a_flow_that_cannot_be_checked_is_logged_and_the_others_still_are(
    shops: Callable[[Context], Shop], tenant: Context, check: Callable[[], None], caplog: pytest.LogCaptureFixture
):
    broken, shop = shops(tenant), shops(tenant)
    report_waiting_for_orders(broken, time_zone="Nowhere/Never")
    broken.read("orders", an_order(1001))
    report_waiting_for_orders(shop)
    shop.read("orders", an_order(1001))

    with caplog.at_level(logging.ERROR, logger="fcon.readiness"):
        check()

    assert f"flow {broken.name('report')}: readiness not checked" in caplog.text
    assert shop.period().state == "waiting"


def test_a_check_asked_to_stop_checks_no_more_flows(shop: Shop, timed_store: Store, term: int):
    report_waiting_for_orders(shop)
    shop.read("orders", an_order(1001))

    check_readiness(timed_store, SCHEDULER, term, should_stop=lambda: True)

    assert shop.periods() == []


def test_slices_read_more_than_a_week_ago_give_no_period(shop: Shop, check: Callable[[], None]):
    report_waiting_for_orders(shop)
    shop.read("orders", an_order(1001))
    shop.clock.at = NOW + timedelta(days=8)

    check()

    assert shop.periods() == []


def test_events_stored_more_than_a_week_ago_give_no_period(shop: Shop, check: Callable[[], None]):
    pushed_report(shop, quiet="10s")
    events_done(shop)
    shop.clock.at = NOW + timedelta(days=8)

    check()

    assert shop.periods() == []


class TenantsLogged(logging.Handler):
    """Keeps the tenant bound when each line is logged, as the log formatter writes it."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.tenants: list[str | None] = []

    def emit(self, record: logging.LogRecord) -> None:
        context = bound()
        self.tenants.append(None if context is None else context.tenant_id)


def test_a_firing_is_logged_with_its_flows_tenant(
    shop: Shop, check: Callable[[], None], caplog: pytest.LogCaptureFixture
):
    report_waiting_for_orders(shop)
    shop.switch_on()
    shop.read("orders", an_order(1001))
    logged = TenantsLogged()
    logger = logging.getLogger("fcon.readiness")
    logger.addHandler(logged)
    try:
        with caplog.at_level(logging.INFO, logger="fcon.readiness"):
            check()
    finally:
        logger.removeHandler(logged)

    assert logged.tenants == [shop.tenant.tenant_id]
