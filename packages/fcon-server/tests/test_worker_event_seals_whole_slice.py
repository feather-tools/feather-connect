"""The event seal of a value split's whole slice fetches its keys and sorts each record found (several-triggers, decision 4).

A polled dataset split by shop takes webhooks beside its cursor. An event names only a key, which
can't say its shop, so it waits in the dataset's whole slice; that slice's event seal fetches the
record, which goes to its shop's slice, or notes a key the shop's system no longer has as not there
in the whole slice. The package's code runs in a real host, as in `test_worker_event_seals`.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from typing import Any, cast
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb
from test_worker_event_seals import Shop, seal_every_slice, task_state

from fcon_sdk.core.partitions import Field, Scheme
from fcon_server.data.listing import record_now
from fcon_server.data.partitions import parse_scheme
from fcon_server.data.reading import start_read
from fcon_server.data.versions import Dataset
from fcon_server.engine.sweeper import add_missing_seal_tasks
from fcon_server.events.inbox import Event
from fcon_server.store.context import Context
from fcon_server.store.tables import CATALOG_DEFINITION, PACKAGE_VERSION
from fcon_server.store.transaction import Store
from fcon_server.syncing import SyncAsked, sync_records
from fcon_server.users.rights import Caller, Role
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


# -- a sync of records of two shops through the whole slice (sync-by-id, ADR 0060; ADR 0061) ------------------


def order(key: int, shop_name: str, status: str) -> dict[str, object]:
    return {"order_id": key, "shop": shop_name, "status": status, "updated_at": "2026-12-28T09:00:00Z"}


def two_shops_held(shop: Shop) -> None:
    """Order 1001 of shop A and 1002 of shop B, held by the hub as "paid"."""
    shop.holds({"1001": order(1001, "A", "paid"), "1002": order(1002, "B", "paid")})
    shop.push("orders", Event("evt-1", key="1001"), Event("evt-2", key="1002"))
    seal_every_slice(shop)


def sync(shop: Shop, *, force: bool = False) -> None:
    """An operator syncs orders 1001 and 1002, a force push or not, and their seal runs."""
    caller = Caller(replace(shop.tenant, reason="the till lost them" if force else None), Role.OPERATOR)
    sync_records(shop.store, caller, SyncAsked(f"{shop.package}.orders", ["1001", "1002"], force=force))
    shop.ready_now()
    seal_every_slice(shop)


@dataclass(frozen=True)
class Answer:
    key: str
    outcome: str | None
    has_version: bool


def answers(shop: Shop) -> list[Answer]:
    """Each id of the sync with its answer, and whether it links the version that changed it."""
    with shop.store.transaction(shop.tenant) as tx:
        return tx.fetch_all(
            Answer,
            "SELECT key, outcome, version_id IS NOT NULL AS has_version FROM fcon.inbox_event"
            " WHERE tenant_id = %(tenant_id)s AND dataset_id = %(id)s AND event_id LIKE 'fcon-sync-%%' ORDER BY key",
            {"id": shop.entry("orders")},
        )


def test_each_id_of_a_sync_changed_in_its_own_shop_is_answered_changed(shop: Shop):
    """The whole slice's seal makes a version in each shop: each answer is matched to its own."""
    two_shops_held(shop)
    shop.holds({"1001": order(1001, "A", "shipped"), "1002": order(1002, "B", "shipped")})

    sync(shop)

    assert answers(shop) == [Answer("1001", "changed", True), Answer("1002", "changed", True)]


@dataclass(frozen=True)
class Forced:
    values: dict[str, object]


def test_a_force_push_of_records_of_two_shops_is_delivered_in_each_records_own_shop(shop: Shop):
    """So it waits in line with that shop's deliveries, and a newer copy sent there never lands first (convention 20)."""
    two_shops_held(shop)

    sync(shop, force=True)

    with shop.store.transaction(shop.tenant) as tx:
        forced = tx.fetch_all(
            Forced,
            'SELECT p."values" FROM fcon.delivery d JOIN fcon.partition p ON p.tenant_id = d.tenant_id'
            " AND p.id = d.partition_id WHERE d.tenant_id = %(tenant_id)s AND p.tenant_id = %(tenant_id)s"
            " AND d.dataset_id = %(id)s AND d.kind = 'forced' ORDER BY p.\"values\"::text",
            {"id": shop.entry("orders")},
        )
    assert forced == [Forced({"shop": "A"}), Forced({"shop": "B"})]


# -- events waiting when a deployment takes the dataset's webhooks away (convention 19) -------------------


def no_longer_takes_events(shop: Shop) -> None:
    """The definition in force no longer takes events by key, as a version without pushes= or compare= says."""
    with shop.store.transaction(shop.tenant) as tx:
        tx.execute(
            "UPDATE fcon.catalog_definition SET definition = definition - 'event_kind' - 'pushes'"
            " WHERE tenant_id = %(tenant_id)s AND entry_id = %(id)s",
            {"id": shop.entry("orders")},
        )


@dataclass(frozen=True)
class EventState:
    state: str
    reason: str | None


def event_states(shop: Shop) -> list[EventState]:
    """Each event of the dataset, its state and the reason its record was set aside, if it was."""
    with shop.store.transaction(shop.tenant) as tx:
        return tx.fetch_all(
            EventState,
            "SELECT e.state, (SELECT a.reason FROM fcon.set_aside_record a WHERE a.tenant_id = %(tenant_id)s"
            " AND a.dataset_id = e.dataset_id AND a.key = e.key AND a.state = 'open' LIMIT 1) AS reason"
            " FROM fcon.inbox_event e WHERE e.tenant_id = %(tenant_id)s AND e.dataset_id = %(id)s",
            {"id": shop.entry("orders")},
        )


GONE_AWAY = (
    "the dataset no longer takes events by key: sync the record again once its code takes them,"
    " or its next poll brings the change"
)


def test_an_event_waiting_when_the_dataset_stops_taking_events_is_set_aside_by_its_seal_saying_so(shop: Shop):
    shop.holds({"1001": order(1001, "A", "paid")})
    shop.push("orders", Event("evt-1", key="1001"))
    no_longer_takes_events(shop)

    shop.sealed()

    assert event_states(shop) == [EventState("set_aside", GONE_AWAY)]


def test_an_event_waiting_with_no_seal_when_the_dataset_stops_taking_events_is_set_aside_by_the_sweeper(shop: Shop):
    shop.holds({"1001": order(1001, "A", "paid")})
    shop.push("orders", Event("evt-1", key="1001"))
    with shop.store.transaction(shop.tenant) as tx:  # its seal task lost
        tx.execute("DELETE FROM fcon.task WHERE tenant_id = %(tenant_id)s AND kind = 'seal'", {})
    no_longer_takes_events(shop)

    add_missing_seal_tasks(shop.store, shop.tenant)

    assert event_states(shop) == [EventState("set_aside", GONE_AWAY)]


# -- an event seal refused by a read of another way: the event holds the bound, not the task (convention 19) --


def plain_read_open_on_the_whole_slice(shop: Shop) -> None:
    """A poll of version 0.9, recorded as if before 1.0 with no pushes=, holds the whole slice open, its tickets unnoted."""
    with shop.store.transaction(shop.tenant) as tx:
        plain = tx.insert(PACKAGE_VERSION, {"package": shop.package, "version": "0.9", "checksum": "test"})["id"]
        rows = tx.fetch_all(
            Definition,
            "SELECT d.entry_id, d.name, d.definition FROM fcon.catalog_definition d WHERE d.tenant_id = %(tenant_id)s"
            " AND d.entry_id = %(id)s",
            {"id": shop.entry("orders")},
        )
        for each in rows:
            definition = {key: value for key, value in each.definition.items() if key not in ("event_kind", "pushes")}
            values = {"package_version_id": plain, "entry_id": each.entry_id, "name": each.name}
            tx.insert(CATALOG_DEFINITION, values | {"definition": Jsonb(definition)})
    dataset = Dataset(shop.entry("orders"), "order_id", parse_scheme("shop"), package_version_id=cast(UUID, plain))
    start_read(shop.store, shop.tenant, dataset).open_changes({})


@dataclass(frozen=True)
class Definition:
    entry_id: UUID
    name: str
    definition: dict[str, Any]


@dataclass(frozen=True)
class Tried:
    state: str
    tries: int


def tried(shop: Shop) -> list[Tried]:
    with shop.store.transaction(shop.tenant) as tx:
        return tx.fetch_all(
            Tried,
            "SELECT state, tries FROM fcon.inbox_event WHERE tenant_id = %(tenant_id)s AND dataset_id = %(id)s",
            {"id": shop.entry("orders")},
        )


def test_an_event_seal_refused_by_a_read_of_another_way_counts_a_try_against_its_events(shop: Shop):
    shop.holds({"1001": order(1001, "A", "paid")})
    shop.push("orders", Event("evt-1", key="1001"))
    plain_read_open_on_the_whole_slice(shop)

    seal = shop.sealed()

    assert (tried(shop), task_state(shop, seal.id)) == ([Tried("waiting", 1)], "done")


def test_a_seal_task_the_sweeper_adds_again_gets_no_fresh_tries_and_the_event_ends_set_aside_at_its_retry_for(
    shop: Shop,
):
    """The bound is the event's own: a replacement task can't reset it, however many come (convention 19)."""
    shop.holds({"1001": order(1001, "A", "paid")})
    shop.push("orders", Event("evt-1", key="1001"))
    plain_read_open_on_the_whole_slice(shop)
    shop.sealed()
    with shop.store.transaction(shop.tenant) as tx:  # its next seal task gone
        tx.execute("DELETE FROM fcon.task WHERE tenant_id = %(tenant_id)s AND kind = 'seal' AND state = 'queued'", {})
    shop.set_setting(shop.tenant, shop.entry("orders"), "retry-for", "0s")  # its retry-for has passed
    shop.ready_now()  # the event's wait has passed
    add_missing_seal_tasks(shop.store, shop.tenant)
    shop.ready_now()

    shop.sealed()

    assert tried(shop) == [Tried("set_aside", 2)]
    assert [each.reason for each in event_states(shop)] == [
        "the record could not be fetched for 0s: a read of another way held its slice: sync the record again once that read ends"
    ]
