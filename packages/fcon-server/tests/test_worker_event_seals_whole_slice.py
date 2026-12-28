"""The event seal of a value split's whole slice fetches its keys and sorts each record found (several-triggers, decision 4).

A polled dataset split by shop takes webhooks beside its cursor. An event names only a key, which
can't say its shop, so it waits in the dataset's whole slice; that slice's event seal fetches the
record, which goes to its shop's slice, or notes a key the shop's system no longer has as not there
in the whole slice. The package's code runs in a real host, as in `test_worker_event_seals`.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from uuid import UUID

import pytest
from test_worker_event_seals import Shop

from fcon_sdk.core.partitions import Field, Scheme
from fcon_server.data.listing import record_now
from fcon_server.data.versions import Dataset
from fcon_server.events.inbox import Event
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.worker.hosts import HostedCode, start_host

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

CODE = """
import json
import pathlib

import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination

HERE = pathlib.Path(__file__).parent


class ShopSystem(fc.Source):
    # The shop's system: its orders, each in one shop, from shop.json, polled or fetched by id.

    def read(self, ctx, pos, partition=None):
        yield fc.Block(list(self._held().values()), last=True)

    def fetch(self, ctx, keys):
        held = self._held()
        yield fc.Block([held[key] for key in keys if key in held],
                       deletes=[fc.Deleted(key) for key in keys if key not in held], last=True)

    def _held(self):
        return json.loads((HERE / "shop.json").read_text())


orders = fc.Dataset("orders", source=ShopSystem(), key="order_id", change=fc.Cursor("updated_at"),
                    partition=fc.ByValue("shop"), pushes=fc.Events())
orders_flow = fc.Flow("orders-copy", orders, to=[MemoryDestination("orders-copy-destination")])
"""


@pytest.fixture
def shop(
    store: Store,
    tenant: Context,
    record_package: Callable[[str], HostedCode],
    set_setting: Callable[[Context, UUID, str, str], None],
    database_url: str,
) -> Iterator[Shop]:
    """The package recorded, its flow switched on, a host of it running."""
    code = record_package(CODE)
    host = start_host(code)
    shop = Shop(store, tenant, code, host, set_setting, database_url)
    set_setting(tenant, shop.entry("orders-copy"), "on", "on")
    yield shop
    host.close()


@dataclass(frozen=True)
class Noted:
    is_present: bool
    values: dict[str, object]


def noted(shop: Shop, key: str) -> Noted | None:
    """Whether the hub holds the key, and the values of the slice its state is kept in."""
    with shop.store.transaction(shop.tenant) as tx:
        return tx.fetch_one(
            Noted,
            'SELECT s.is_present, p."values" FROM fcon.record_state s'
            " JOIN fcon.partition p ON p.tenant_id = s.tenant_id AND p.id = s.partition_id"
            " WHERE s.tenant_id = %(tenant_id)s AND p.tenant_id = %(tenant_id)s"
            " AND s.dataset_id = %(dataset_id)s AND s.key = %(key)s",
            {"dataset_id": shop.entry("orders"), "key": key},
        )


def test_a_key_fetched_by_the_whole_slices_seal_lands_in_its_shops_slice(shop: Shop):
    shop.holds({"1001": {"order_id": 1001, "shop": "A", "status": "paid", "updated_at": "2026-12-28T09:00:00Z"}})

    shop.push_and_seal("orders", Event("evt-1", key="1001"))

    orders = Dataset(id=shop.entry("orders"), key_field="order_id", scheme=Scheme((Field("shop", "value", "shop"),)))
    found = record_now(shop.store, shop.tenant, orders, "1001")
    assert found is not None and (found.slice_name, found.fields["status"]) == ("Shop A", "paid")


def test_a_key_the_shops_system_does_not_have_is_noted_not_there_in_the_whole_slice(shop: Shop):
    shop.holds({})

    shop.push_and_seal("orders", Event("evt-1", key="1001"))

    assert noted(shop, "1001") == Noted(is_present=False, values={})
