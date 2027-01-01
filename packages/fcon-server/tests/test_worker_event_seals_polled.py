"""The event seal of a polled dataset that takes webhooks beside its cursor (several-triggers, decisions 1 and 6).

Its events wait when a deployment takes the webhooks away, and a read of another way holding its
slice: each ends with a lasting answer rather than wait forever (convention 19). The package's code
runs in a real host, as in `test_worker_event_seals`.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb
from test_worker_event_seals import Shop, task_state

from fcon_server.catalog.recording import hold_catalog
from fcon_server.data.partitions import parse_scheme
from fcon_server.data.reading import start_read
from fcon_server.data.versions import Dataset
from fcon_server.engine.sweeper import add_missing_seal_tasks
from fcon_server.events.claims import NO_LONGER_IN_CODE
from fcon_server.events.inbox import Event
from fcon_server.store.context import Context
from fcon_server.store.tables import CATALOG_DEFINITION, PACKAGE_VERSION
from fcon_server.store.transaction import Store, Transaction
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
                    pushes=fc.Events())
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


def order(key: int, shop_name: str, status: str) -> dict[str, object]:
    return {"order_id": key, "shop": shop_name, "status": status, "updated_at": "2026-12-28T09:00:00Z"}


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


def test_events_still_waiting_after_a_seal_of_a_dataset_no_longer_in_the_code_are_set_aside_saying_so(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
):
    shop.holds({"1001": order(1001, "A", "paid"), "1002": order(1002, "A", "paid")})
    shop.push("orders", Event("evt-1", key="1001"), Event("evt-2", key="1002"))
    monkeypatch.setattr("fcon_server.events.claims.SEAL_AT", 1)  # the seal takes one; the other still waits
    with shop.store.transaction(shop.tenant) as tx:  # a version without the dataset was installed
        tx.execute(
            "UPDATE fcon.catalog_entry SET is_in_code = false WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": shop.entry("orders")},
        )

    shop.sealed()

    assert EventState("set_aside", NO_LONGER_IN_CODE) in event_states(shop)


def test_an_event_waiting_with_no_seal_when_the_dataset_stops_taking_events_is_set_aside_by_the_sweeper(shop: Shop):
    shop.holds({"1001": order(1001, "A", "paid")})
    shop.push("orders", Event("evt-1", key="1001"))
    with shop.store.transaction(shop.tenant) as tx:  # its seal task lost
        tx.execute("DELETE FROM fcon.task WHERE tenant_id = %(tenant_id)s AND kind = 'seal'", {})
    no_longer_takes_events(shop)

    add_missing_seal_tasks(shop.store, shop.tenant)

    assert event_states(shop) == [EventState("set_aside", GONE_AWAY)]


def test_a_fetch_whose_dataset_stops_taking_events_before_its_seal_still_seals_what_it_fetched(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
):
    """A deployment took the webhooks away between the source's answer and the seal: the answer is kept, no next seal."""
    shop.holds({"1001": order(1001, "A", "paid")})
    shop.push("orders", Event("evt-1", key="1001"))

    def deployed_first(tx: Transaction, package: str) -> None:
        no_longer_takes_events(shop)
        hold_catalog(tx, package)

    monkeypatch.setattr("fcon_server.worker.event_seals.hold_catalog", deployed_first)

    seal = shop.sealed()

    assert (event_states(shop), task_state(shop, seal.id)) == ([EventState("done", None)], "done")


# -- an event seal refused by a read of another way: the event holds the bound, not the task (convention 19) --


def plain_read_open_on_the_slice(shop: Shop) -> None:
    """A poll of version 0.9, recorded as if before 1.0 with no pushes=, holds the slice open, its tickets unnoted."""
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
    dataset = Dataset(shop.entry("orders"), "order_id", parse_scheme(""), package_version_id=cast(UUID, plain))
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
    plain_read_open_on_the_slice(shop)

    seal = shop.sealed()

    assert (tried(shop), task_state(shop, seal.id)) == ([Tried("waiting", 1)], "done")


def test_a_seal_task_the_sweeper_adds_again_gets_no_fresh_tries_and_the_event_ends_set_aside_at_its_retry_for(
    shop: Shop,
):
    """The bound is the event's own: a replacement task can't reset it, however many come (convention 19)."""
    shop.holds({"1001": order(1001, "A", "paid")})
    shop.push("orders", Event("evt-1", key="1001"))
    plain_read_open_on_the_slice(shop)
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
