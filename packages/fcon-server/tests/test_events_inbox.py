"""Storing pushed events in the inbox (events-and-readiness, design decisions 1 and 2; ADR 0038).

Each event is taken once per dataset, its repeats counted; it waits in its key's slice; checked at
the edge (id, key, payload); and the slice's hosted seal task, in the flow's day's run, starts a
few seconds later, or at once when `SEAL_AT` events wait. Another tenant's events are never seen.
"""

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import psycopg
import pytest
from server_kit import PushedCatalog, a_catalog, a_pushed_catalog

from fcon_sdk.core.partitions import Field, Scheme, slice_values
from fcon_server.data.partitions import ensure_partition
from fcon_server.events.inbox import (
    SEAL_AT,
    Event,
    EventRefusedError,
    NotPushedError,
    PushedDataset,
    StoredCounts,
    ask_again,
    pushed_dataset,
    store_events,
)
from fcon_server.store.clock import FixedClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import ConnectionSource, Store

pytestmark = pytest.mark.database

type SetSetting = Callable[[Context, UUID, str, str], None]


@pytest.fixture
def pushed(store: Store, tenant: Context) -> PushedCatalog:
    """A dataset of full events of the test's tenant, with one flow, switched off."""
    return a_pushed_catalog(store, tenant)


def dataset_of(store: Store, context: Context, name: str) -> PushedDataset:
    with store.transaction(context) as tx:
        return pushed_dataset(tx, name)


def store_in(store: Store, context: Context, catalog: PushedCatalog, *events: Event) -> StoredCounts:
    dataset = dataset_of(store, context, catalog.dataset)
    with store.transaction(context) as tx:
        return store_events(tx, dataset, list(events))


def an_order_event(event_id: str, order_id: int = 1001, **more: object) -> Event:
    return Event(event_id, record={"order_id": order_id, "amount": "10.00", **more})


@dataclass(frozen=True)
class InboxRow:
    kind: str
    key: str
    state: str
    payload: object
    partition_values: dict[str, object]
    sequence: int | None
    source: str | None
    is_deleted: bool


INBOX = """
    SELECT e.kind, e.key, e.state, e.payload, p."values" AS partition_values, e.sequence, e.source, e.is_deleted
    FROM fcon.inbox_event e
    JOIN fcon.partition p ON p.tenant_id = e.tenant_id AND p.id = e.partition_id
    WHERE e.tenant_id = %(tenant_id)s AND p.tenant_id = %(tenant_id)s AND e.dataset_id = %(dataset_id)s
    ORDER BY e.created_at, e.id
"""


def inbox(store: Store, context: Context, catalog: PushedCatalog) -> list[InboxRow]:
    with store.transaction(context) as tx:
        return tx.fetch_all(InboxRow, INBOX, {"dataset_id": catalog.dataset_id})


# -- the dataset ------------------------------------------------------------------------------------


def test_a_pushed_dataset_is_found_by_its_full_name(store: Store, tenant: Context, pushed: PushedCatalog):
    found = dataset_of(store, tenant, pushed.dataset)

    assert found == PushedDataset(
        pushed.dataset_id, pushed.dataset, "order_id", Scheme((Field("bucket", "bucket", buckets=4),)), "full"
    )


def test_a_dataset_not_in_the_catalog_is_not_found(store: Store, tenant: Context):
    with pytest.raises(LookupError):
        dataset_of(store, tenant, "shop.nothing")


def test_a_dataset_not_fed_by_events_is_refused(store: Store, tenant: Context):
    dataset_id, _ = a_catalog(store, tenant, {})
    with store.transaction(tenant) as tx:
        name = tx.fetch_one(
            Name,
            "SELECT name FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": dataset_id},
        )
    assert name is not None

    with pytest.raises(NotPushedError):
        dataset_of(store, tenant, name.name)


@dataclass(frozen=True)
class Name:
    name: str


# -- a polled dataset that takes events by key beside its cursor (several-triggers, decisions 1 and 4) --


def test_a_polled_datasets_webhook_is_signed_as_its_pushes_say(store: Store, tenant: Context):
    polled = a_pushed_catalog(store, tenant, event_kind="trigger", polled_with="pushes", webhook="shop_webhook")

    found = dataset_of(store, tenant, polled.dataset)

    assert (found.event_kind, found.webhook_secret, found.signature) == ("trigger", "shop_webhook", "hmac-sha256")


def test_a_polled_dataset_compared_without_pushes_takes_events_but_no_webhook(store: Store, tenant: Context):
    compared = a_pushed_catalog(store, tenant, event_kind="trigger", polled_with="compare", webhook="shop_webhook")

    found = dataset_of(store, tenant, compared.dataset)

    assert (found.event_kind, found.webhook_secret, found.signature) == ("trigger", None, None)


BY_SHOP = [{"name": "shop", "kind": "value", "source": "shop", "buckets": 0}]


def test_an_event_whose_key_cannot_say_its_slice_waits_in_the_whole_slice(store: Store, tenant: Context):
    by_shop = a_pushed_catalog(store, tenant, event_kind="trigger", polled_with="pushes", partition=BY_SHOP)

    store_in(store, tenant, by_shop, Event("evt-1", key="1001"))

    [row] = inbox(store, tenant, by_shop)
    assert (row.key, row.partition_values) == ("1001", {})


def test_a_record_asked_for_again_whose_key_cannot_say_its_slice_waits_in_the_whole_slice(
    store: Store, tenant: Context
):
    """The hub asking again follows the inbox's one rule (#207 decision 4)."""
    by_shop = a_pushed_catalog(store, tenant, event_kind="trigger", polled_with="pushes", partition=BY_SHOP)
    with store.transaction(tenant) as tx:
        ask_again(tx, by_shop.dataset, ["1001"])

    [row] = inbox(store, tenant, by_shop)
    assert (row.key, row.partition_values) == ("1001", {})


def test_a_record_asked_for_again_gives_the_slice_it_waits_in_for_its_seal(store: Store, tenant: Context):
    by_shop = a_pushed_catalog(store, tenant, event_kind="trigger", polled_with="pushes", partition=BY_SHOP)
    scheme = Scheme((Field("shop", "value", "shop"),))
    with store.transaction(tenant) as tx:
        asking = ask_again(tx, by_shop.dataset, ["1001"])
        whole = ensure_partition(tx, by_shop.dataset_id, scheme, {})

    assert asking is not None and asking[1] == [whole.id]


# -- keeping an event ----------------------------------------------------------------------------------


def test_a_full_event_waits_in_its_keys_slice_with_its_record(store: Store, tenant: Context, pushed: PushedCatalog):
    store_in(store, tenant, pushed, an_order_event("evt-1"))

    [row] = inbox(store, tenant, pushed)
    assert (row.kind, row.key, row.state, row.payload, row.partition_values) == (
        "full",
        "1001",
        "waiting",
        {"order_id": 1001, "amount": "10.00"},
        slice_values(Scheme((Field("bucket", "bucket", buckets=4),)), {}, "1001"),
    )


def test_a_trigger_event_names_its_key_with_no_payload(store: Store, tenant: Context):
    triggers = a_pushed_catalog(store, tenant, event_kind="trigger")

    store_in(store, tenant, triggers, Event("evt-1", key="1001"))

    [row] = inbox(store, tenant, triggers)
    assert (row.kind, row.key, row.payload) == ("trigger", "1001", None)


@pytest.mark.parametrize(
    "event",
    [
        Event("evt-1", record={"order_id": 1001, "amount": "10.00"}),
        Event("evt-1", record={"order_id": 1001}, is_deleted=True),
        Event("evt-1", key="1001", is_deleted=True),
        Event("evt-1", record={"order_id": 1001}, key="1001"),
        Event("evt-1", record={"status": "paid"}, key="1001"),
    ],
    ids=["a record", "a record deleted", "a key deleted", "a record and its key", "a key and part of a record"],
)
def test_an_event_to_a_dataset_that_fetches_is_kept_by_its_key_alone(store: Store, tenant: Context, event: Event):
    """The source is asked for the record as it is now: the rest of what came is dropped, a delete too."""
    triggers = a_pushed_catalog(store, tenant, event_kind="trigger")

    store_in(store, tenant, triggers, event)

    [row] = inbox(store, tenant, triggers)
    assert (row.kind, row.key, row.payload, row.is_deleted) == ("trigger", "1001", None, False)


def test_an_event_keeps_the_sources_sequence_and_envelope(store: Store, tenant: Context, pushed: PushedCatalog):
    event = Event("evt-1", record={"order_id": 1001}, sequence=7, source="shop", is_deleted=True)

    store_in(store, tenant, pushed, event)

    [row] = inbox(store, tenant, pushed)
    assert (row.sequence, row.source, row.is_deleted) == (7, "shop", True)


def test_the_events_taken_are_counted(store: Store, tenant: Context, pushed: PushedCatalog):
    counts = store_in(store, tenant, pushed, an_order_event("evt-1"), an_order_event("evt-2", 1002))

    assert counts == StoredCounts(taken=2, repeated=0)


# -- taken once ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Repeats:
    repeats: int


REPEATS = """
    SELECT repeats FROM fcon.inbox_event_id
    WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s AND event_id = %(event_id)s
"""


def repeats(store: Store, context: Context, catalog: PushedCatalog, event_id: str) -> int | None:
    with store.transaction(context) as tx:
        found = tx.fetch_one(Repeats, REPEATS, {"dataset_id": catalog.dataset_id, "event_id": event_id})
    return None if found is None else found.repeats


def test_an_event_sent_again_is_counted_as_a_repeat(store: Store, tenant: Context, pushed: PushedCatalog):
    store_in(store, tenant, pushed, an_order_event("evt-1"))

    counts = store_in(store, tenant, pushed, an_order_event("evt-1"), an_order_event("evt-2", 1002))

    assert counts == StoredCounts(taken=1, repeated=1)


def test_an_event_sent_again_is_kept_once(store: Store, tenant: Context, pushed: PushedCatalog):
    store_in(store, tenant, pushed, an_order_event("evt-1"))

    store_in(store, tenant, pushed, an_order_event("evt-1", amount="12.00"))

    assert [row.payload for row in inbox(store, tenant, pushed)] == [{"order_id": 1001, "amount": "10.00"}]


def test_a_repeat_is_counted_on_its_taken_id(store: Store, tenant: Context, pushed: PushedCatalog):
    store_in(store, tenant, pushed, an_order_event("evt-1"))

    store_in(store, tenant, pushed, an_order_event("evt-1"))
    store_in(store, tenant, pushed, an_order_event("evt-1"))

    assert repeats(store, tenant, pushed, "evt-1") == 2


def test_the_same_id_twice_in_one_call_is_taken_once(store: Store, tenant: Context, pushed: PushedCatalog):
    counts = store_in(store, tenant, pushed, an_order_event("evt-1"), an_order_event("evt-1", amount="12.00"))

    assert (counts, [row.payload for row in inbox(store, tenant, pushed)]) == (
        StoredCounts(taken=1, repeated=1),
        [{"order_id": 1001, "amount": "10.00"}],
    )


def waiting_on_a_lock(database_url: str) -> bool:
    with psycopg.connect(database_url) as connection:
        row = connection.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
        ).fetchone()
    return row is not None and row[0] > 0


def test_two_transactions_storing_the_same_event_take_it_once(
    store: Store, tenant: Context, pushed: PushedCatalog, database_url: str
):
    dataset = dataset_of(store, tenant, pushed.dataset)
    second: list[StoredCounts] = []

    def store_again() -> None:
        with store.transaction(tenant) as tx:
            second.append(store_events(tx, dataset, [an_order_event("evt-1", amount="12.00")]))

    with store.transaction(tenant) as tx:
        first = store_events(tx, dataset, [an_order_event("evt-1")])
        other = threading.Thread(target=store_again)
        other.start()
        deadline = datetime.now(UTC) + timedelta(seconds=10)
        while not waiting_on_a_lock(database_url) and datetime.now(UTC) < deadline:
            pass  # the other transaction waits for this one's taken id
    other.join(timeout=10)

    assert (first, second, len(inbox(store, tenant, pushed))) == (
        StoredCounts(taken=1, repeated=0),
        [StoredCounts(taken=0, repeated=1)],
        1,
    )


# -- tenants ----------------------------------------------------------------------------------------


def test_another_tenants_event_of_the_same_id_is_taken_in_its_own_tenant(
    store: Store, tenant: Context, new_tenant: Callable[[], Context]
):
    other = new_tenant()
    mine, theirs = a_pushed_catalog(store, tenant), a_pushed_catalog(store, other)
    store_in(store, other, theirs, an_order_event("evt-1"))

    counts = store_in(store, tenant, mine, an_order_event("evt-1"))

    assert counts == StoredCounts(taken=1, repeated=0)


def test_another_tenants_events_are_never_seen(store: Store, tenant: Context, new_tenant: Callable[[], Context]):
    other = new_tenant()
    theirs = a_pushed_catalog(store, other)
    store_in(store, other, theirs, an_order_event("evt-1"))

    assert inbox(store, tenant, theirs) == []


def test_another_tenants_dataset_is_not_found(store: Store, tenant: Context, new_tenant: Callable[[], Context]):
    theirs = a_pushed_catalog(store, new_tenant())

    with pytest.raises(LookupError):
        dataset_of(store, tenant, theirs.dataset)


# -- checked at the edge ------------------------------------------------------------------------------

LARGE = "x" * (256 * 1024)


@pytest.mark.parametrize(
    "event",
    [
        Event("", record={"order_id": 1001}),
        Event("e" * 201, record={"order_id": 1001}),
        Event("evt-1", record={"order_id": "k" * 201}),
        Event("evt-1", record={"order_id": ""}),
        Event("evt-1", record={"amount": "10.00"}),
        Event("evt-1", record={"order_id": 1001, "note": LARGE}),
        Event("evt-1", record={"order_id": 1001, "at": datetime(2026, 10, 18, tzinfo=UTC)}),
        Event("evt-1", key="1001"),
        Event("evt-1", record={"order_id": 1001}, key="1001"),
        Event("evt-1", record={"order_id": 1001, "_fcon_source_key": "1001"}),
        Event("evt-1", record={"order_id": 1001}, sequence=2**63),
        Event("evt-1", record={"order_id": 1001, "note": "a\x00b"}),
        Event("evt-1", record={"order_id": 1001, "a\x00b": 1}),
        Event("evt-1\x00", record={"order_id": 1001}),
        Event("evt-1", record={"order_id": 1001}, source="shop\x00"),
        Event("evt-1", record={"order_id": {"shop": 12, "id": 1001}}),
        Event("evt-1", record={"order_id": Decimal("1E+3")}),
        Event("evt-1", record={"order_id": True}),
    ],
    ids=[
        "empty id",
        "id too long",
        "key too long",
        "empty key",
        "no key field",
        "payload too large",
        "payload not json",
        "full event without its record",
        "key beside a record",
        "a field name the hub keeps for itself",
        "number beyond 64 bits",
        "a NUL in a value",
        "a NUL in a field name",
        "a NUL in the id",
        "a NUL in the envelope",
        "a composite key",
        "a key with an exponent",
        "a key true or false",
    ],
)
def test_a_full_event_that_breaks_a_rule_is_refused(store: Store, tenant: Context, pushed: PushedCatalog, event: Event):
    with pytest.raises(EventRefusedError):
        store_in(store, tenant, pushed, event)


@pytest.mark.parametrize(
    "event",
    [
        Event("evt-1", key="k" * 201),
        Event("evt-1", key=""),
        Event("evt-1"),
        Event("evt-1", is_deleted=True),
        Event("evt-1", record={"amount": "10.00"}),
        Event("evt-1", record={"order_id": 10.5}),
        Event("evt-1", record={"order_id": 1001}, key="1002"),
    ],
    ids=["key too long", "empty key", "no key", "deleted with no key", "a record with no key", "a key not whole",
         "two keys"],
)  # fmt: skip
def test_a_trigger_event_that_breaks_a_rule_is_refused(store: Store, tenant: Context, event: Event):
    triggers = a_pushed_catalog(store, tenant, event_kind="trigger")

    with pytest.raises(EventRefusedError):
        store_in(store, tenant, triggers, event)


def test_a_record_spelling_a_backslash_before_u0000_is_kept(store: Store, tenant: Context, pushed: PushedCatalog):
    store_in(store, tenant, pushed, Event("evt-1", record={"order_id": 1001, "note": "\\u0000"}))

    assert len(inbox(store, tenant, pushed)) == 1


def test_a_refusal_says_which_event_and_why(store: Store, tenant: Context, pushed: PushedCatalog):
    with pytest.raises(EventRefusedError) as caught:
        store_in(store, tenant, pushed, an_order_event("evt-1"), Event("evt-2", record={"amount": "1"}))

    assert (caught.value.number, str(caught.value)) == (2, "event 2: a record has no order_id, the dataset's key")


def test_a_call_with_a_refused_event_keeps_none_of_its_events(store: Store, tenant: Context, pushed: PushedCatalog):
    with pytest.raises(EventRefusedError):
        store_in(store, tenant, pushed, an_order_event("evt-1"), Event("", record={"order_id": 1002}))

    assert (inbox(store, tenant, pushed), repeats(store, tenant, pushed, "evt-1")) == ([], None)


# -- the slice's seal task ------------------------------------------------------------------------------


@dataclass(frozen=True)
class SealTask:
    flow_id: UUID
    package_version: str
    is_hosted: bool
    trigger: str
    starts_in: timedelta
    started_by: str
    day: date
    time_zone: str


SEAL_TASKS = """
    SELECT t.flow_id, t.package_version, t.is_hosted, t.trigger, t.not_before - statement_timestamp() AS starts_in,
        r.started_by, r.day, r.time_zone
    FROM fcon.task t
    JOIN fcon.run r ON r.tenant_id = t.tenant_id AND r.id = t.run_id
    JOIN fcon.partition p ON p.tenant_id = t.tenant_id AND p.id = t.partition_id
    WHERE t.tenant_id = %(tenant_id)s AND r.tenant_id = %(tenant_id)s AND p.tenant_id = %(tenant_id)s
        AND t.kind = 'seal' AND p.dataset_id = %(dataset_id)s
    ORDER BY p.values_key
"""


def seal_tasks(store: Store, context: Context, catalog: PushedCatalog) -> list[SealTask]:
    with store.transaction(context) as tx:
        return tx.fetch_all(SealTask, SEAL_TASKS, {"dataset_id": catalog.dataset_id})


def switched_on(set_setting: SetSetting, context: Context, catalog: PushedCatalog, *flows: str) -> None:
    for flow in flows or tuple(catalog.flows):
        set_setting(context, catalog.flows[flow], "on", "on")


def test_no_flow_switched_on_gets_no_seal_task(store: Store, tenant: Context, pushed: PushedCatalog):
    store_in(store, tenant, pushed, an_order_event("evt-1"))

    assert seal_tasks(store, tenant, pushed) == []


def test_each_slice_with_an_event_gets_a_hosted_seal_task_of_the_flow(
    store: Store, tenant: Context, pushed: PushedCatalog, set_setting: SetSetting
):
    switched_on(set_setting, tenant, pushed)
    events = [an_order_event(f"evt-{order_id}", order_id) for order_id in range(1001, 1021)]
    buckets = {
        slice_values(Scheme((Field("bucket", "bucket", buckets=4),)), {}, str(o))["bucket"] for o in range(1001, 1021)
    }

    store_in(store, tenant, pushed, *events)

    tasks = seal_tasks(store, tenant, pushed)
    assert [(task.flow_id, task.package_version, task.is_hosted) for task in tasks] == [
        (pushed.flows["orders-copy"], "1.0", True)
    ] * len(buckets)


def test_an_events_seal_task_is_urgent_work(
    store: Store, tenant: Context, pushed: PushedCatalog, set_setting: SetSetting
):
    switched_on(set_setting, tenant, pushed)

    store_in(store, tenant, pushed, an_order_event("evt-1"))

    assert [task.trigger for task in seal_tasks(store, tenant, pushed)] == ["event"]


def test_a_seal_task_waits_a_few_seconds_by_the_databases_clock(
    store: Store, tenant: Context, pushed: PushedCatalog, set_setting: SetSetting
):
    switched_on(set_setting, tenant, pushed)

    store_in(store, tenant, pushed, an_order_event("evt-1"))

    [task] = seal_tasks(store, tenant, pushed)
    assert timedelta(seconds=1) < task.starts_in <= timedelta(seconds=2)


def test_more_events_of_a_slice_join_its_waiting_seal_task(
    store: Store, tenant: Context, pushed: PushedCatalog, set_setting: SetSetting
):
    switched_on(set_setting, tenant, pushed)
    store_in(store, tenant, pushed, an_order_event("evt-1"))

    store_in(store, tenant, pushed, an_order_event("evt-2"))

    assert len(seal_tasks(store, tenant, pushed)) == 1


def test_a_seal_task_starts_at_once_when_enough_events_of_its_slice_wait(
    store: Store, tenant: Context, set_setting: SetSetting
):
    one_slice = a_pushed_catalog(store, tenant, buckets=1)
    switched_on(set_setting, tenant, one_slice)
    store_in(store, tenant, one_slice, *[an_order_event(f"evt-{n}", n) for n in range(SEAL_AT - 1)])

    store_in(store, tenant, one_slice, an_order_event("evt-last", SEAL_AT))

    [task] = seal_tasks(store, tenant, one_slice)
    assert task.starts_in <= timedelta(0)


def test_a_seal_task_waits_while_fewer_events_of_its_slice_wait(store: Store, tenant: Context, set_setting: SetSetting):
    one_slice = a_pushed_catalog(store, tenant, buckets=1)
    switched_on(set_setting, tenant, one_slice)

    store_in(store, tenant, one_slice, *[an_order_event(f"evt-{n}", n) for n in range(SEAL_AT - 1)])

    [task] = seal_tasks(store, tenant, one_slice)
    assert task.starts_in > timedelta(0)


def in_back_off(database_url: str, context: Context) -> None:
    """The tenant's waiting events failed their fetch: none may be claimed for ten minutes."""
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "UPDATE fcon.inbox_event SET not_before = now() + interval '10 minutes'"
            " WHERE tenant_id = %(tenant_id)s AND state = 'waiting'",
            {"tenant_id": context.tenant_id},
        )


def test_events_waiting_out_a_failed_fetch_never_start_a_seal_task_at_once(
    store: Store, tenant: Context, set_setting: SetSetting, database_url: str
):
    one_slice = a_pushed_catalog(store, tenant, buckets=1)
    switched_on(set_setting, tenant, one_slice)
    store_in(store, tenant, one_slice, *[an_order_event(f"evt-{n}", n) for n in range(SEAL_AT - 1)])
    in_back_off(database_url, tenant)

    store_in(store, tenant, one_slice, an_order_event("evt-last", SEAL_AT))

    [task] = seal_tasks(store, tenant, one_slice)
    assert task.starts_in > timedelta(0)


def test_events_behind_an_earlier_one_of_their_key_waiting_a_try_never_start_a_seal_task_at_once(
    store: Store, tenant: Context, set_setting: SetSetting, database_url: str
):
    """Adversarial I2: no seal may claim them, so starting one now would only find nothing, again and again."""
    one_slice = a_pushed_catalog(store, tenant, buckets=1)
    switched_on(set_setting, tenant, one_slice)
    store_in(store, tenant, one_slice, an_order_event("evt-first", 1001))
    in_back_off(database_url, tenant)

    store_in(store, tenant, one_slice, *[an_order_event(f"evt-{n}", 1001) for n in range(SEAL_AT)])

    [task] = seal_tasks(store, tenant, one_slice)
    assert task.starts_in > timedelta(0)


def test_events_behind_an_earlier_one_of_their_key_waiting_a_try_start_a_seal_task_at_once_where_it_fetches(
    store: Store, tenant: Context, set_setting: SetSetting, database_url: str
):
    """Newest-version-wins, decision 4: where fetch is in force, the earlier one, stored with its record before, holds back none."""
    one_slice = a_pushed_catalog(store, tenant, buckets=1, event_kind="trigger")
    switched_on(set_setting, tenant, one_slice)
    store_in(store, tenant, one_slice, Event("evt-first", key="1001"))
    in_back_off(database_url, tenant)
    with psycopg.connect(database_url) as connection:  # stored with its record, under a version that could not fetch
        connection.execute(
            "UPDATE fcon.inbox_event SET kind = 'full', payload = '{\"order_id\": 1001}' WHERE tenant_id = %(tenant_id)s",
            {"tenant_id": tenant.tenant_id},
        )

    store_in(store, tenant, one_slice, *[Event(f"evt-{n}", key="1001") for n in range(SEAL_AT)])

    [task] = seal_tasks(store, tenant, one_slice)
    assert task.starts_in <= timedelta(0)


def test_a_new_event_brings_its_slices_later_seal_task_forward(
    store: Store, tenant: Context, pushed: PushedCatalog, set_setting: SetSetting, database_url: str
):
    switched_on(set_setting, tenant, pushed)
    store_in(store, tenant, pushed, an_order_event("evt-1"))
    with psycopg.connect(database_url) as connection:  # its events wait out a failed fetch
        connection.execute(
            "UPDATE fcon.task SET not_before = now() + interval '10 minutes' WHERE tenant_id = %(tenant_id)s",
            {"tenant_id": tenant.tenant_id},
        )

    store_in(store, tenant, pushed, an_order_event("evt-2"))

    [task] = seal_tasks(store, tenant, pushed)
    assert task.starts_in <= timedelta(seconds=2)


def test_the_seal_task_is_the_first_switched_on_flows_by_name(store: Store, tenant: Context, set_setting: SetSetting):
    two_flows = a_pushed_catalog(store, tenant, flows=("c-copy", "b-copy", "a-copy"))
    switched_on(set_setting, tenant, two_flows, "c-copy", "b-copy")

    store_in(store, tenant, two_flows, an_order_event("evt-1"))

    assert [task.flow_id for task in seal_tasks(store, tenant, two_flows)] == [two_flows.flows["b-copy"]]


def test_the_seal_task_is_in_the_flows_days_run(
    store_source: ConnectionSource, tenant: Context, pushed: PushedCatalog, set_setting: SetSetting
):
    switched_on(set_setting, tenant, pushed)
    set_setting(tenant, pushed.flows["orders-copy"], "time-zone", "Pacific/Kiritimati")
    # Noon in UTC today, so the inbox has the day: in Kiritimati (UTC+14) it is already tomorrow.
    noon = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0)
    at_noon = Store(store_source, FixedClock(noon), new_id)

    store_in(at_noon, tenant, pushed, an_order_event("evt-1"))

    [task] = seal_tasks(at_noon, tenant, pushed)
    assert (task.started_by, task.day, task.time_zone) == ("day", noon.date() + timedelta(days=1), "Pacific/Kiritimati")


def test_events_on_two_calls_share_the_days_run(
    store: Store, tenant: Context, pushed: PushedCatalog, set_setting: SetSetting
):
    switched_on(set_setting, tenant, pushed)
    store_in(store, tenant, pushed, an_order_event("evt-1", 1001))

    store_in(store, tenant, pushed, an_order_event("evt-2", 1002), an_order_event("evt-3", 1003))

    with store.transaction(tenant) as tx:
        runs = tx.fetch_all(
            Name,
            "SELECT started_by AS name FROM fcon.run WHERE tenant_id = %(tenant_id)s AND flow_id = %(flow_id)s",
            {"flow_id": pushed.flows["orders-copy"]},
        )
    assert runs == [Name("day")]


# -- the log ----------------------------------------------------------------------------------------------


def test_storing_events_is_logged_with_counts_never_a_key_or_payload(
    store: Store, tenant: Context, pushed: PushedCatalog, caplog: pytest.LogCaptureFixture
):
    with caplog.at_level(logging.INFO, logger="fcon.events"):
        store_in(store, tenant, pushed, an_order_event("evt-1", 987654, note="secret-note"))

    [line] = [record.getMessage() for record in caplog.records if record.name == "fcon.events"]
    assert "1 taken, 0 repeated" in line
    assert "987654" not in line and "secret-note" not in line


def test_storing_events_is_logged_naming_the_tenant(
    store: Store, tenant: Context, pushed: PushedCatalog, caplog: pytest.LogCaptureFixture
):
    with caplog.at_level(logging.INFO, logger="fcon.events"):
        store_in(store, tenant, pushed, an_order_event("evt-1"))

    [line] = [record.getMessage() for record in caplog.records if record.name == "fcon.events"]
    assert f"tenant {tenant.tenant_id}" in line
