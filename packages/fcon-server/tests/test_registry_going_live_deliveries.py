"""What becomes of a dropped flow's waiting deliveries when a switch is taken live (issue 179, convention 19).

A deliver task not started moves, with its delivery, to the flow and version that have its route
now, so the new version sends it, once and in order. When the route left the code too, nothing can
send the delivery: it ends skipped, saying why, and blocks nothing should the route come back.
"""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from delivery_kit import fail
from server_kit import DATASET_DEFINITION, Ledger, an_order
from switch_kit import definitions_of, installed, switched_on

from fcon_server.budgets import budget_waits
from fcon_server.delivery import operating
from fcon_server.delivery.left_behind import OTHER_DATASET, REPLACES_SLICES, REVERSE_LEFT, ROUTE_LEFT
from fcon_server.delivery.order import lock_slices
from fcon_server.engine.claims import ClaimedTask, claim
from fcon_server.engine.settings import default_settings
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.worker.versions import hostable_versions

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

ORDERS, ROUTE = "shop-flows.orders", "shop-flows.orders-to-crm"
OPEN_ORDERS = "shop-flows.open-orders"
OLD_FLOW, NEW_FLOW = "shop-flows.orders-sync", "shop-flows.orders-feed"


def version_with(
    number: str,
    flow: str,
    *,
    has_route: bool = True,
    can_reverse: bool = False,
    dataset: str = ORDERS,
    write_mode: str = "upsert",
    renamed_from: str | None = None,
) -> bytes:
    """shop-flows `number`'s answer: its one flow, its dataset, and the flow's route to the CRM unless it has none."""
    route: dict[str, Any] = {"name": ROUTE, "flow": flow, "dataset": dataset, "write_mode": write_mode}
    if can_reverse:
        route["destination"] = {"can_reverse": True}
    return definitions_of(
        number,
        flows=[{"name": flow, "dataset": dataset, "routes": [ROUTE] if has_route else []}],
        datasets=[{"name": dataset, "renamed_from": renamed_from, **DATASET_DEFINITION}],
        routes=[route] if has_route else [],
    )


@dataclass(frozen=True)
class Id:
    id: UUID


@dataclass(frozen=True)
class Task:
    """A delivery's task: its state, its flow's name, its version, and whether it waits for a budget."""

    state: str
    flow: str
    package_version: str
    waits_for_budget: str | None


@dataclass
class Shop:
    """shop-flows 1.2 switched on, its one flow delivering orders to the CRM."""

    store: Store
    tenant: Context
    ledger: Ledger

    def switch(self, flow: str, **changed: Any) -> None:
        """1.3 installed and switched on, with the one flow `flow`, its route or dataset `changed` as `version_with` takes it."""
        installed(self.store, self.tenant, "1.3", version_with("1.3", flow, **changed))
        switched_on(self.store, self.tenant, "1.3")

    def tasks(self, delivery_id: UUID) -> list[Task]:
        """The delivery's tasks, oldest first."""
        with self.store.transaction(self.tenant) as tx:
            return tx.fetch_all(
                Task,
                "SELECT t.state, f.name AS flow, t.package_version, t.waits_for_budget FROM fcon.task t"
                " JOIN fcon.catalog_entry f ON f.tenant_id = t.tenant_id AND f.id = t.flow_id"
                " WHERE t.tenant_id = %(tenant_id)s AND f.tenant_id = %(tenant_id)s AND t.delivery_id = %(id)s"
                " ORDER BY t.created_at, t.id",
                {"id": delivery_id},
            )

    def task_id(self, delivery_id: UUID) -> UUID:
        """The id of the delivery's one task."""
        with self.store.transaction(self.tenant) as tx:
            [found] = tx.fetch_all(
                Id,
                "SELECT id FROM fcon.task WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s",
                {"id": delivery_id},
            )
        return found.id

    def claimed(self, version: str) -> ClaimedTask | None:
        """The next deliver task a worker hosting shop-flows `version` alone would take."""
        with self.store.transaction(self.tenant) as tx:
            return claim(tx, default_settings(), hosted=[("shop-flows", version)], kinds=["deliver"])


@pytest.fixture
def shop(store: Store, tenant: Context) -> Shop:
    installed(store, tenant, "1.2", version_with("1.2", OLD_FLOW, can_reverse=True))
    switched_on(store, tenant, "1.2")
    with store.transaction(tenant) as tx:
        dataset, route = (
            tx.fetch_one(
                Id,
                "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND name = %(name)s",
                {"name": each},
            )
            for each in (ORDERS, ROUTE)
        )
    assert dataset is not None and route is not None
    return Shop(store, tenant, Ledger(store, tenant, dataset.id, route.id))


class TestTheRouteIsStillInTheCode:
    def test_the_new_version_takes_the_waiting_deliveries_oldest_first(self, shop: Shop):
        first, second = shop.ledger.seal(an_order(1)), shop.ledger.seal(an_order(1, amount="11.00"))

        shop.switch(NEW_FLOW)

        moved = [Task("queued", NEW_FLOW, "1.3", None)]
        assert (shop.tasks(first), shop.tasks(second)) == (moved, moved)
        assert (shop.ledger.read(first).state, shop.ledger.read(second).state) == ("waiting", "waiting")
        assert shop.claimed("1.2") is None
        taken = shop.claimed("1.3")
        assert taken is not None and taken.delivery_id == first
        assert [each.version for each in hostable_versions(shop.store, shop.tenant)] == ["1.3"]

    def test_a_delivery_cut_short_goes_on_from_its_block_done(self, shop: Shop):
        """The same delivery goes on, so what it sent already is not sent again."""
        delivery_id = shop.ledger.seal(an_order(1))
        shop.ledger.started(delivery_id)

        shop.switch(NEW_FLOW)

        assert shop.ledger.read(delivery_id).state == "applying"
        assert shop.tasks(delivery_id) == [Task("queued", NEW_FLOW, "1.3", None)]

    def test_one_waiting_for_a_budget_is_queued_to_ask_the_new_versions(
        self, shop: Shop, force_task: Callable[..., None]
    ):
        delivery_id = shop.ledger.seal(an_order(1))
        force_task(
            shop.tenant,
            shop.task_id(delivery_id),
            state="waiting",
            waiting_reason="budget",
            waits_for_budget="crm-calls",
            budget_waits_without_progress=2,
            not_before=datetime.now(UTC) + timedelta(hours=20),  # the old budget's window
        )

        shop.switch(NEW_FLOW)

        assert shop.tasks(delivery_id) == [Task("queued", NEW_FLOW, "1.3", None)]
        with shop.store.transaction(shop.tenant) as tx:  # its waits were the old budget's
            assert budget_waits(tx, shop.task_id(delivery_id)).budget_waits_without_progress == 0
        assert shop.claimed("1.3") is not None  # it asks at once

    def test_one_another_transaction_holds_for_a_moment_is_moved_once_let_go(self, shop: Shop):
        """A budget's wake locks the tasks it queues again: the switch waits for it, or the task would stay behind."""
        delivery_id = shop.ledger.seal(an_order(1))
        with ThreadPoolExecutor() as pool:
            with shop.store.transaction(shop.tenant) as tx:
                tx.execute(
                    "UPDATE fcon.task SET row_version = row_version + 1"
                    " WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s",
                    {"id": delivery_id},
                )
                switching = pool.submit(shop.switch, NEW_FLOW)
                with suppress(TimeoutError):
                    switching.result(timeout=3)  # it waits for this transaction
            switching.result(timeout=30)

        assert shop.tasks(delivery_id) == [Task("queued", NEW_FLOW, "1.3", None)]


def test_a_renamed_datasets_deliveries_go_on_and_nothing_is_sent_twice(shop: Shop):
    """The same dataset under a new name: its route goes on, and does not start again from the state."""
    delivery_id = shop.ledger.seal(an_order(1))

    shop.switch(NEW_FLOW, dataset="shop-flows.sales-orders", renamed_from=ORDERS)

    assert shop.ledger.deliveries() == [delivery_id]
    assert shop.tasks(delivery_id) == [Task("queued", NEW_FLOW, "1.3", None)]


def test_a_delivery_of_a_dataset_its_route_no_longer_reads_is_skipped(shop: Shop):
    """The route starts from its new dataset's state; the new version's code never gets the old dataset's records."""
    delivery_id = shop.ledger.seal(an_order(1))

    shop.switch(NEW_FLOW, dataset=OPEN_ORDERS)

    found = shop.ledger.read(delivery_id)
    assert (found.state, found.reason) == ("skipped", OTHER_DATASET)
    assert [task.state for task in shop.tasks(delivery_id)] == ["cancelled"]


def test_a_route_that_now_replaces_whole_slices_gets_the_slices_state_instead_of_the_changes(shop: Shop):
    """Sent only the changes, its destination would remove every record of the slice that did not change."""
    first, second = shop.ledger.seal(an_order(1), an_order(2)), shop.ledger.seal(an_order(1, amount="11.00"))

    shop.switch(NEW_FLOW, write_mode="replace_slice")

    assert [(shop.ledger.read(each).state, shop.ledger.read(each).reason) for each in (first, second)] == [
        ("skipped", REPLACES_SLICES),
        ("skipped", REPLACES_SLICES),
    ]
    [catch_up] = [each for each in shop.ledger.deliveries() if each not in (first, second)]
    made = shop.ledger.read(catch_up)
    assert (made.state, made.kind, made.content) == ("waiting", "catch_up", "state")
    assert shop.tasks(catch_up) == [Task("queued", NEW_FLOW, "1.3", None)]


def test_a_delivery_an_operator_skipped_before_the_switch_stays_skipped(shop: Shop):
    """Skipped, never tried, its task not yet cancelled: the switch does not send its slice after all."""
    delivery_id = shop.ledger.seal(an_order(1))
    shop.ledger.run(lambda tx: operating.skip(tx, delivery_id, "a wrong price"))

    shop.switch(NEW_FLOW, write_mode="replace_slice")

    assert shop.ledger.deliveries() == [delivery_id]
    assert shop.ledger.read(delivery_id).reason == "a wrong price"


class TestTheRouteLeftTheCodeToo:
    def ended(self, shop: Shop, delivery_id: UUID) -> tuple[str, str | None, list[str]]:
        """The delivery's state and reason, and its tasks' states."""
        found = shop.ledger.read(delivery_id)
        return found.state, found.reason, [task.state for task in shop.tasks(delivery_id)]

    def test_a_waiting_delivery_is_skipped_saying_why(self, shop: Shop):
        delivery_id = shop.ledger.seal(an_order(1))

        shop.switch(NEW_FLOW, has_route=False)

        assert self.ended(shop, delivery_id) == ("skipped", ROUTE_LEFT, ["cancelled"])

    def test_one_cut_short_is_skipped_too(self, shop: Shop):
        delivery_id = shop.ledger.seal(an_order(1))
        shop.ledger.started(delivery_id)
        lose_leases(shop)

        shop.switch(NEW_FLOW, has_route=False)

        assert self.ended(shop, delivery_id) == ("skipped", ROUTE_LEFT, ["cancelled"])

    def test_a_failed_one_queued_to_be_tried_again_is_skipped_too(self, shop: Shop):
        delivery_id = shop.ledger.seal(an_order(1))
        fail(shop.ledger, delivery_id)

        shop.switch(NEW_FLOW, has_route=False)

        assert self.ended(shop, delivery_id) == ("skipped", ROUTE_LEFT, ["cancelled"])

    def test_a_reverse_not_finished_is_given_up(self, shop: Shop):
        delivery_id = shop.ledger.seal(an_order(1))
        shop.ledger.apply(delivery_id)
        shop.ledger.run(lambda tx: tx.execute("DELETE FROM fcon.task WHERE tenant_id = %(tenant_id)s", {}))
        shop.ledger.run(lambda tx: operating.reverse(tx, delivery_id, "sent by mistake"))

        shop.switch(NEW_FLOW, has_route=False)

        assert self.ended(shop, delivery_id) == ("applied", REVERSE_LEFT, ["cancelled"])

    def test_a_delivery_held_for_a_person_stays_held(self, shop: Shop):
        delivery_id = shop.ledger.seal(an_order(1))
        shop.ledger.hold_whole(delivery_id)

        shop.switch(NEW_FLOW, has_route=False)

        assert shop.ledger.read(delivery_id).state == "held"

    def test_a_seal_holding_the_slice_never_blocks_the_switch(self, shop: Shop):
        """The seal waits for the catalog the switch holds, so the switch never waits for the seal's slice."""
        delivery_id = shop.ledger.seal(an_order(1))
        partition_id = shop.ledger.read(delivery_id).partition_id

        with shop.store.transaction(shop.tenant) as sealing:
            lock_slices(sealing, [(shop.ledger.route_id, partition_id)])
            shop.switch(NEW_FLOW, has_route=False)

        assert self.ended(shop, delivery_id) == ("skipped", ROUTE_LEFT, ["cancelled"])

    def test_one_a_command_is_sending_right_now_is_left_to_it(self, shop: Shop):
        delivery_id = shop.ledger.seal(an_order(1))
        shop.ledger.started(delivery_id)  # `fcon data deliver`: its attempt's lease is live

        shop.switch(NEW_FLOW, has_route=False)

        assert shop.ledger.read(delivery_id).state == "applying"
        assert [task.state for task in shop.tasks(delivery_id)] == ["queued"]


def lose_leases(shop: Shop) -> None:
    """Every running attempt's lease ends, as when its sender died."""
    shop.ledger.run(
        lambda tx: tx.execute(
            "UPDATE fcon.delivery_attempt SET lease_ends_at = statement_timestamp() - interval '1 second'"
            " WHERE tenant_id = %(tenant_id)s",
            {},
        )
    )
