"""The share of a budget's calls that urgent and scheduled work each leave the other (urgent-work-first; ADR 0056).

In a budget whose source can fetch by key, neither may use the last tenth of a window by itself, so a
long comparison can't use up the calls an event needs, nor a stream of events those a poll needs. A
wait ends when calls are given back that the waiter's own sort may use. Each test has a tenant of
its own, its budget `shop-api` allowing 100 calls a day.
"""

from dataclasses import dataclass
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb
from server_kit import a_delivery

from fcon_server.budgets.blocks import Block, Granted, MustWait, give_back, take
from fcon_server.budgets.waits import park
from fcon_server.engine.claims import claim
from fcon_server.engine.settings import default_settings
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.engine.triggers import Trigger
from fcon_server.store.context import Context
from fcon_server.store.tables import BUDGET, CATALOG_DEFINITION, CATALOG_ENTRY, PACKAGE_VERSION
from fcon_server.store.transaction import Store

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]


@dataclass(frozen=True)
class _State:
    state: str


@dataclass
class ShopApi:
    """The budget `shop-api`, and the calls taken from it."""

    store: Store
    tenant: Context

    def takes(self, calls: int, *, is_urgent: bool) -> int:
        """Takes up to `calls` calls, a block at a time; gives how many were granted before a wait."""
        granted = 0
        while granted < calls:
            answer = self.asks(calls - granted, is_urgent=is_urgent)
            if isinstance(answer, MustWait):
                return granted
            granted += answer.calls
        return granted

    def asks(self, want: int, *, is_urgent: bool) -> Block | MustWait:
        """Asks for one block."""
        answer = take(self.store, self.tenant.tenant_id, "shop-api", "normal", want, 1, is_urgent=is_urgent)
        if isinstance(answer, Granted):
            return answer.block
        assert isinstance(answer, MustWait)
        return answer

    def parks(self, flow_id: UUID, trigger: Trigger) -> UUID:
        """A task of the trigger, claimed and parked waiting for the budget; gives its id."""
        with self.store.transaction(self.tenant) as tx:
            add_task(tx, NewTask("deliver", flow_id, "1.0.0", delivery_id=a_delivery(tx), trigger=trigger))
        with self.store.transaction(self.tenant) as tx:
            claimed = claim(tx, default_settings())
        waits = self.asks(1, is_urgent=trigger == "event")
        assert claimed is not None and isinstance(waits, MustWait)
        with self.store.transaction(self.tenant) as tx:
            park(tx, claimed, "shop-api", waits.until)
        return claimed.id

    def state(self, task_id: UUID) -> str:
        """The task's state."""
        query = "SELECT state FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s"
        with self.store.transaction(self.tenant) as tx:
            found = tx.fetch_one(_State, query, {"id": task_id})
        assert found is not None
        return found.state


@pytest.fixture
def shop_api(store: Store, tenant: Context) -> ShopApi:
    """The budget, allowing 100 calls a day, named by a dataset whose source can fetch by key."""
    definition = {"name": "shop.orders", "budget": "shop-api", "source": {"implements": ["fetch"]}}
    with store.transaction(tenant) as tx:
        version = tx.insert(PACKAGE_VERSION, {"package": "shop", "version": "1.0", "checksum": "0" * 64})["id"]
        entry = {"kind": "dataset", "name": "shop.orders", "package": "shop", "is_in_code": True}
        dataset = tx.insert(CATALOG_ENTRY, entry | {"package_version_id": version})["id"]
        code = {"package_version_id": version, "entry_id": dataset, "name": "shop.orders"}
        tx.insert(CATALOG_DEFINITION, code | {"definition": Jsonb(definition)})
        tx.insert(BUDGET, {"name": "shop-api", "per_day": 100})
    return ShopApi(store, tenant)


def test_an_event_finds_calls_after_a_long_comparison_took_all_it_may(shop_api: ShopApi):
    assert shop_api.takes(500, is_urgent=False) == 90

    assert shop_api.takes(500, is_urgent=True) == 10


def test_a_poll_finds_calls_after_a_stream_of_events_took_all_they_may(shop_api: ShopApi):
    assert shop_api.takes(500, is_urgent=True) == 90

    assert shop_api.takes(500, is_urgent=False) == 10


def test_calls_given_back_are_taken_off_their_own_sorts_count(shop_api: ShopApi, database_url: str):
    shop_api.takes(30, is_urgent=False)
    block = shop_api.asks(10, is_urgent=True)
    assert isinstance(block, Block)

    give_back(shop_api.store, shop_api.tenant.tenant_id, block, unused=4)

    with psycopg.connect(database_url) as connection:
        used = connection.execute(
            "SELECT used, used_urgent FROM fcon.budget_window WHERE tenant_id = %s AND length = 'day'",
            [shop_api.tenant.tenant_id],
        ).fetchone()
    assert used == (36, 6)


def test_urgent_calls_of_a_window_that_has_passed_are_forgotten(shop_api: ShopApi, database_url: str):
    shop_api.takes(500, is_urgent=True)
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "UPDATE fcon.budget_window SET window_start = window_start - interval '2 days' WHERE tenant_id = %s",
            [shop_api.tenant.tenant_id],
        )

    assert shop_api.takes(500, is_urgent=True) == 90


def test_calls_given_back_that_only_urgent_work_may_use_wake_only_it(shop_api: ShopApi, flow_id: UUID):
    shop_api.takes(500, is_urgent=False)
    last = shop_api.asks(10, is_urgent=True)
    assert isinstance(last, Block)
    waiting = {trigger: shop_api.parks(flow_id, trigger) for trigger in ("event", "comparison")}

    give_back(shop_api.store, shop_api.tenant.tenant_id, last, unused=5)

    assert {trigger: shop_api.state(task) for trigger, task in waiting.items()} == {
        "event": "queued",
        "comparison": "waiting",
    }


def test_calls_given_back_that_only_scheduled_work_may_use_wake_only_it(shop_api: ShopApi, flow_id: UUID):
    shop_api.takes(500, is_urgent=True)
    last = shop_api.asks(10, is_urgent=False)
    assert isinstance(last, Block)
    waiting = {trigger: shop_api.parks(flow_id, trigger) for trigger in ("event", "poll")}

    give_back(shop_api.store, shop_api.tenant.tenant_id, last, unused=5)

    assert {trigger: shop_api.state(task) for trigger, task in waiting.items()} == {
        "event": "waiting",
        "poll": "queued",
    }
