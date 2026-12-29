"""Starting a delivery: per route and slice, by commit number, one writer at a time (design decision 3).

And the attempt's lease (the design's adversarial review, point 2): a start refuses while another
attempt's lease is live, and ends one whose lease passed as crashed.
"""

import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

import psycopg
import pytest

from fcon_sdk.core.partitions import Field, Scheme, Values
from fcon_server.data.reading import start_read
from fcon_server.data.versions import Dataset
from fcon_server.delivery import ledger, order
from fcon_server.delivery.ledger import StateMoveError
from fcon_server.delivery.order import BeingDelivered, Paused, Started, WaitingBehind
from fcon_server.store.context import Context
from fcon_server.store.tables import CATALOG_ENTRY
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

type NewCatalog = Callable[[Context, Mapping[str, Mapping[str, object]]], tuple[UUID, dict[str, UUID]]]
type SetSetting = Callable[[Context, UUID, str, str], None]

BY_DAY = Scheme((Field("day", "day", "ordered_at"),))


def an_order(order_id: int, day: str = "2026-10-18", amount: str = "10.00") -> dict[str, object]:
    return {"order_id": order_id, "ordered_at": f"{day}T09:30:00+00:00", "amount": Decimal(amount)}


@dataclass
class Route:
    """A route of a dataset of its own, and the deliveries its seals made, oldest first."""

    store: Store
    tenant: Context
    dataset_id: UUID
    route_id: UUID

    def seal(self, *records: dict[str, object], slices: list[Values] | None = None) -> UUID:
        """Reads and seals the records; gives the id of the newest delivery."""
        read = start_read(self.store, self.tenant, Dataset(self.dataset_id, "order_id", BY_DAY), slices)
        read.add(list(records))
        read.seal()
        return self.deliveries()[-1]

    def deliveries(self) -> list[UUID]:
        with self.store.transaction(self.tenant) as tx:
            return [
                row.id
                for row in tx.fetch_all(
                    Id,
                    "SELECT id FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s"
                    " ORDER BY commit_number, id",
                    {"route_id": self.route_id},
                )
            ]

    def start(
        self, delivery_id: UUID, most_block_size: int | None = None
    ) -> Started | WaitingBehind | Paused | BeingDelivered:
        with self.store.transaction(self.tenant) as tx:
            return order.start(tx, delivery_id, most_block_size=most_block_size)

    def move(self, delivery_id: UUID, *states: ledger.DeliveryState) -> None:
        for state in states:
            with self.store.transaction(self.tenant) as tx:
                ledger.move(tx, ledger.read(tx, delivery_id), state)

    def state(self, delivery_id: UUID) -> str:
        with self.store.transaction(self.tenant) as tx:
            return ledger.read(tx, delivery_id).state


@dataclass(frozen=True)
class Id:
    id: UUID


@pytest.fixture
def route(store: Store, tenant: Context, new_catalog: NewCatalog) -> Route:
    dataset_id, routes = new_catalog(tenant, {"warehouse": {}})
    return Route(store, tenant, dataset_id, routes["warehouse"])


@dataclass(frozen=True)
class Attempt:
    number: int
    state: str
    is_leased: bool


def attempts(route: Route, delivery_id: UUID) -> list[tuple[int, str, bool]]:
    with route.store.transaction(route.tenant) as tx:
        found = tx.fetch_all(
            Attempt,
            "SELECT number, state, coalesce(lease_ends_at > statement_timestamp(), false) AS is_leased"
            " FROM fcon.delivery_attempt WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s ORDER BY number",
            {"id": delivery_id},
        )
    return [(attempt.number, attempt.state, attempt.is_leased) for attempt in found]


def test_the_first_delivery_of_a_slice_starts(route: Route):
    delivery_id = route.seal(an_order(1001))

    started = route.start(delivery_id)

    assert (started, route.state(delivery_id)) == (Started(delivery_id, 1, 5000), "applying")


def test_a_first_start_cuts_its_blocks_to_the_most_it_is_allowed(route: Route):
    """call-budgets, design decision 9: a budget's window allows fewer calls than the route's batch-size."""
    delivery_id = route.seal(an_order(1001))

    started = route.start(delivery_id, most_block_size=1000)

    assert started == Started(delivery_id, 1, 1000, is_cut_to_fit=True)


def test_a_most_above_the_batch_size_cuts_nothing(route: Route):
    delivery_id = route.seal(an_order(1001))

    assert route.start(delivery_id, most_block_size=9000) == Started(delivery_id, 1, 5000)


def test_a_later_start_keeps_the_first_starts_block_size_whatever_it_is_allowed(route: Route, database_url: str):
    """A block's number is part of its changes' idempotency keys."""
    delivery_id = route.seal(an_order(1001))
    route.start(delivery_id, most_block_size=1000)
    end_lease(database_url, delivery_id)  # the first attempt ends, so a second may start

    assert route.start(delivery_id, most_block_size=10) == Started(delivery_id, 2, 1000)


def test_a_started_delivery_has_a_running_attempt_with_a_live_lease(route: Route):
    delivery_id = route.seal(an_order(1001))

    route.start(delivery_id)

    assert attempts(route, delivery_id) == [(1, "running", True)]


def test_a_delivery_keeps_the_routes_batch_size_as_its_block_size(route: Route, set_setting: SetSetting):
    set_setting(route.tenant, route.route_id, "batch-size", "100")
    delivery_id = route.seal(an_order(1001))

    started = route.start(delivery_id)

    assert isinstance(started, Started) and started.block_size == 100


def test_a_later_delivery_waits_behind_an_earlier_one_not_done(route: Route):
    first = route.seal(an_order(1001))
    later = route.seal(an_order(1001, amount="12.00"))

    assert (route.start(later), route.state(later)) == (WaitingBehind(first, "waiting"), "waiting")


def test_a_later_delivery_waits_behind_a_failed_one(route: Route):
    first = route.seal(an_order(1001))
    later = route.seal(an_order(1001, amount="12.00"))
    route.move(first, "applying", "failed")

    assert route.start(later) == WaitingBehind(first, "failed")


def test_a_later_delivery_starts_once_the_earlier_one_is_done(route: Route):
    first = route.seal(an_order(1001))
    later = route.seal(an_order(1001, amount="12.00"))
    route.move(first, "skipped")

    assert isinstance(route.start(later), Started)


def test_another_slice_goes_on_while_one_waits_behind_a_failure(route: Route):
    """A failure stops its own slice only (several-triggers, decision 5)."""
    failed = route.seal(an_order(1001))
    route.move(failed, "applying", "failed")
    route.seal(an_order(1001, amount="12.00"))
    other_slice = route.seal(an_order(1002, day="2026-10-19"))

    assert isinstance(route.start(other_slice), Started)


def test_a_later_delivery_of_another_slice_waits_behind_an_earlier_one_that_can_start(route: Route):
    """Where records can move between slices, one slice applies at a time, the earliest first."""
    earlier = route.seal(an_order(1001))
    other_slice = route.seal(an_order(1002, day="2026-10-19"))

    assert route.start(other_slice) == WaitingBehind(earlier, "waiting")


def test_a_paused_route_answers_paused_until(route: Route, set_setting: SetSetting):
    set_setting(route.tenant, route.route_id, "paused-until", "2999-01-01T00:00:00+00:00")
    delivery_id = route.seal(an_order(1001))

    answer = route.start(delivery_id)

    assert isinstance(answer, Paused)
    assert (answer.until, route.state(delivery_id)) == (datetime.fromisoformat("2999-01-01T00:00:00+00:00"), "waiting")


def test_a_pause_that_ended_lets_the_delivery_start(route: Route, set_setting: SetSetting):
    set_setting(route.tenant, route.route_id, "paused-until", "2000-01-01T00:00:00+00:00")
    delivery_id = route.seal(an_order(1001))

    assert isinstance(route.start(delivery_id), Started)


def test_a_delivery_being_delivered_is_not_started_again(route: Route):
    delivery_id = route.seal(an_order(1001))
    route.start(delivery_id)

    assert route.start(delivery_id) == BeingDelivered(delivery_id, 1)


def end_lease(database_url: str, delivery_id: UUID) -> None:
    with psycopg.connect(database_url) as connection:
        connection.execute(
            b"UPDATE fcon.delivery_attempt SET lease_ends_at = statement_timestamp() - interval '1 second'"
            b" WHERE delivery_id = %s",
            [delivery_id],
        )


def test_a_start_ends_an_attempt_whose_lease_passed_as_crashed(route: Route, database_url: str):
    delivery_id = route.seal(an_order(1001))
    route.start(delivery_id)
    end_lease(database_url, delivery_id)

    started = route.start(delivery_id)

    assert (started, attempts(route, delivery_id)) == (
        Started(delivery_id, 2, 5000),
        [(1, "crashed", False), (2, "running", True)],
    )


def test_a_delivery_applying_resumes_ahead_of_an_earlier_one_made_since_and_that_one_waits(
    route: Route, database_url: str
):
    # An approver releasing records of commit 1 while commit 2 applies makes such a one (Codex review, round 2).
    earlier = route.seal(an_order(1001))
    applying = route.seal(an_order(1001, amount="12.00"))
    route.move(earlier, "skipped")
    route.start(applying)
    end_lease(database_url, applying)
    with psycopg.connect(database_url) as connection:
        connection.execute(b"UPDATE fcon.delivery SET state = 'waiting' WHERE id = %s", [earlier])

    resumed = route.start(applying)

    assert (resumed, route.start(earlier)) == (Started(applying, 2, 5000), WaitingBehind(applying, "applying"))


def test_a_delivery_done_is_not_started(route: Route):
    delivery_id = route.seal(an_order(1001))
    route.move(delivery_id, "skipped")

    with pytest.raises(StateMoveError, match="a skipped delivery cannot start"):
        route.start(delivery_id)


def hold_slice_lock(connection: psycopg.Connection[tuple[object, ...]], route: Route, delivery_id: UUID) -> None:
    """Takes the delivery's route-and-slice lock in a transaction of the connection's own, as `start` takes it."""
    with route.store.transaction(route.tenant) as tx:
        delivery = ledger.read(tx, delivery_id)
    connection.execute(
        b"SELECT pg_advisory_xact_lock(%s, hashtext(%s || ':' || %s::text || ':' || %s::text))",
        [order.ORDER_LOCK_CLASS, route.tenant.tenant_id, delivery.route_id, delivery.partition_id],
    )


def wait_until_waiting_for_locks(database_url: str, count: int) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with psycopg.connect(database_url) as connection:
            row = connection.execute(
                b"SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted AND classid = ANY(%s)",
                [[order.ORDER_LOCK_CLASS, order.ROUTE_LOCK_CLASS]],
            ).fetchone()
        if row is not None and row[0] == count:
            return
        time.sleep(0.01)
    pytest.fail(f"{count} starts never waited for the route's or the slice's lock")


def test_two_starts_racing_on_one_delivery_start_it_once(route: Route, database_url: str):
    delivery_id = route.seal(an_order(1001))
    answers: list[object] = []
    with psycopg.connect(database_url) as holder:
        hold_slice_lock(holder, route, delivery_id)
        racers = [threading.Thread(target=lambda: answers.append(route.start(delivery_id))) for _ in range(2)]
        for racer in racers:
            racer.start()
        wait_until_waiting_for_locks(database_url, 2)
    for racer in racers:
        racer.join()

    assert sorted(type(answer).__name__ for answer in answers) == ["BeingDelivered", "Started"]


def test_a_delivery_of_a_route_no_longer_in_the_code_is_not_started(route: Route):
    delivery_id = route.seal(an_order(1001))
    with route.store.transaction(route.tenant) as tx:
        tx.update(CATALOG_ENTRY, {"id": route.route_id}, {"is_in_code": False}, 1)

    with pytest.raises(LookupError, match="in the code"):
        route.start(delivery_id)
