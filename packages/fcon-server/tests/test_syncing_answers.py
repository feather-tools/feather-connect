"""The answers of a sync by id (sync-by-id, design decision 3; ADR 0060).

One answer per id in the order given: what its seal found, or that it waits and why, or that it
was set aside and why; and the routes it went to, each with how far it got. The answers that need a
seal run the real event seal of `test_worker_event_seals`; the others store a sync and look at it.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import psycopg
import pytest
from server_kit import PushedCatalog, a_pushed_catalog
from test_worker_event_seals import Shop, force_pushed, running_shop, seal_every_slice, synced

from fcon_server.delivery import ledger, order, recording, sending
from fcon_server.delivery.order import Started
from fcon_server.events.claims import set_aside
from fcon_server.events.inbox import Event
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store
from fcon_server.syncing import SyncAsked, sync_records
from fcon_server.syncing.answers import (
    BEING_ASKED,
    FLOW_OFF,
    IdAnswer,
    RouteAnswer,
    recent_syncs,
    sync_answers,
)
from fcon_server.users.rights import Caller, NotAllowedError, Role
from fcon_server.worker.hosts import HostedCode

pytestmark = pytest.mark.database

type SetSetting = Callable[[Context, UUID, str, str], None]


def operator(context: Context) -> Caller:
    return Caller(replace(context, reason="lost downstream"), Role.OPERATOR)


# -- answers a seal gives ------------------------------------------------------------------------------


@pytest.fixture
def shop(
    store: Store,
    tenant: Context,
    record_package: Callable[[str], HostedCode],
    set_setting: SetSetting,
    database_url: str,
) -> Iterator[Shop]:
    """The package of `test_worker_event_seals` recorded, its flows on, a host of it running."""
    yield from running_shop(store, tenant, record_package, set_setting, database_url)


def fetched(shop: Shop) -> str:
    return f"{shop.package}.fetched"


def held_and_sealed(shop: Shop, *keys: str) -> dict[str, dict[str, object]]:
    held: dict[str, dict[str, object]] = {key: {"order_id": int(key), "status": "paid"} for key in keys}
    shop.holds(held)
    shop.push("fetched", *[Event(f"evt-{key}", key=key) for key in keys])
    seal_every_slice(shop)
    return held


@dataclass(frozen=True)
class Delivery:
    id: UUID
    route: str


def deliveries(shop: Shop, kind: str) -> dict[str, UUID]:
    """The dataset's newest delivery of this kind on each route, by the route's local name."""
    with shop.store.transaction(shop.tenant) as tx:
        found = tx.fetch_all(
            Delivery,
            "SELECT d.id, e.name AS route FROM fcon.delivery d"
            " JOIN fcon.catalog_entry e ON e.tenant_id = %(tenant_id)s AND e.id = d.route_id"
            " WHERE d.tenant_id = %(tenant_id)s AND d.dataset_id = %(dataset_id)s AND d.kind = %(kind)s"
            " ORDER BY d.commit_number, d.id",
            {"dataset_id": shop.entry("fetched"), "kind": kind},
        )
    return {each.route.removeprefix(f"{shop.package}."): each.id for each in found}


def moved(shop: Shop, delivery_id: UUID, *states: ledger.DeliveryState) -> None:
    for state in states:
        with shop.store.transaction(shop.tenant) as tx:
            ledger.move(tx, ledger.read(tx, delivery_id), state)


def test_each_id_is_answered_in_the_order_given(shop: Shop):
    held = held_and_sealed(shop, "1001", "1002", "1003")
    shop.holds({"1001": {"order_id": 1001, "status": "shipped"}, "1002": held["1002"]})

    started = synced(shop, "1004", "1003", "1002", "1001")
    seal_every_slice(shop)

    found = sync_answers(shop.store, operator(shop.tenant), fetched(shop), started.id)
    assert [(each.id, each.answer) for each in found.answers] == [
        ("1004", "not_found"),
        ("1003", "deleted"),
        ("1002", "unchanged"),
        ("1001", "changed"),
    ]
    assert (found.answered, found.is_waiting) == (4, False)


def test_a_changed_id_names_its_version_and_the_routes_its_live_delivery_goes_to(shop: Shop):
    held_and_sealed(shop, "1001")
    shop.holds({"1001": {"order_id": 1001, "status": "shipped"}})

    started = synced(shop, "1001")
    seal_every_slice(shop)

    [answer] = sync_answers(shop.store, operator(shop.tenant), fetched(shop), started.id).answers
    assert answer == IdAnswer(
        "1001",
        "changed",
        2,
        None,
        is_forced=False,
        routes=(RouteAnswer("crm", "waiting"), RouteAnswer("fetched-copy-destination", "waiting")),
    )


@pytest.mark.parametrize(
    ("states", "said"),
    [(("held",), "held"), (("applying", "failed"), "failed")],
    ids=["held", "failed"],
)
def test_a_route_says_how_far_its_delivery_got(shop: Shop, states: tuple[ledger.DeliveryState, ...], said: str):
    held_and_sealed(shop, "1001")
    shop.holds({"1001": {"order_id": 1001, "status": "shipped"}})
    started = synced(shop, "1001")
    seal_every_slice(shop)

    moved(shop, deliveries(shop, "live")["crm"], *states)

    [answer] = sync_answers(shop.store, operator(shop.tenant), fetched(shop), started.id).answers
    assert answer.routes[0] == RouteAnswer("crm", said)  # type: ignore[arg-type]


def test_a_route_its_delivery_sent_the_id_to_says_sent(shop: Shop):
    held_and_sealed(shop, "1001")
    sent_whole(shop, deliveries(shop, "live")["crm"])
    shop.holds({"1001": {"order_id": 1001, "status": "shipped"}})
    started = synced(shop, "1001")
    seal_every_slice(shop)

    sent_whole(shop, deliveries(shop, "live")["crm"])

    [answer] = sync_answers(shop.store, operator(shop.tenant), fetched(shop), started.id).answers
    assert answer.routes[0] == RouteAnswer("crm", "sent")


def test_a_route_paused_says_until_when(shop: Shop):
    held_and_sealed(shop, "1001")
    shop.holds({"1001": {"order_id": 1001, "status": "shipped"}})
    until = (datetime.now(UTC) + timedelta(hours=1)).replace(microsecond=0)
    shop.set_setting(shop.tenant, shop.entry("crm"), "paused-until", until.isoformat())
    started = synced(shop, "1001")
    seal_every_slice(shop)

    [answer] = sync_answers(shop.store, operator(shop.tenant), fetched(shop), started.id).answers

    assert answer.routes[0] == RouteAnswer("crm", "paused", until)


def test_a_force_pushed_id_found_unchanged_names_the_routes_ticked(shop: Shop):
    held_and_sealed(shop, "1001")

    started = force_pushed(shop, "1001", routes=("crm",))
    seal_every_slice(shop)

    found = sync_answers(shop.store, operator(shop.tenant), fetched(shop), started.id)
    [answer] = found.answers
    assert (found.is_force, found.routes, found.reason) == (True, ("crm",), "lost downstream")
    assert (answer.answer, answer.is_forced, answer.routes) == ("unchanged", True, (RouteAnswer("crm", "waiting"),))


def test_a_force_push_behind_a_change_held_for_approval_waits_for_approval(shop: Shop):
    held_and_sealed(shop, "1001")
    moved(shop, deliveries(shop, "live")["crm"], "held")

    started = force_pushed(shop, "1001", routes=("crm",))
    seal_every_slice(shop)

    [answer] = sync_answers(shop.store, operator(shop.tenant), fetched(shop), started.id).answers
    assert answer.routes == (RouteAnswer("crm", "held"),)


def sent_whole(shop: Shop, delivery_id: UUID) -> None:
    """Sends the delivery as a sender does: its changes through the route's check, each applied."""
    with shop.store.transaction(shop.tenant) as tx:
        attempt = order.start(tx, delivery_id)
        assert isinstance(attempt, Started), attempt
        for block in sending.blocks_to_send(tx, attempt):
            changes = sending.block_changes(tx, attempt, block.number).changes
            answers = [recording.Answer.to(each, "applied", dest_id=f"C-{each.key}") for each in changes]
            recording.block_done(tx, attempt, block.number, answers, sent=changes)
        recording.finish(tx, attempt)


def test_a_force_pushed_id_the_routes_check_left_out_is_answered_left_out_not_sent(shop: Shop):
    """The answer comes from what was sent of the id, never from the delivery's state alone (#207)."""
    held_and_sealed(shop, "1001")
    sent_whole(shop, deliveries(shop, "live")["crm"])
    started = force_pushed(shop, "1001", routes=("crm",))
    seal_every_slice(shop)
    with shop.store.transaction(shop.tenant) as tx:  # a newer copy of 1001 is recorded at the crm meanwhile
        tx.execute(
            "UPDATE fcon.cross_reference SET applied_commit = applied_commit + 100"
            " WHERE tenant_id = %(tenant_id)s AND key = '1001'",
            {},
        )
    forced = deliveries(shop, "forced")["crm"]

    sent_whole(shop, forced)

    [answer] = sync_answers(shop.store, operator(shop.tenant), fetched(shop), started.id).answers
    assert (shop_state(shop, forced), answer.routes) == ("applied", (RouteAnswer("crm", "left_out"),))


def test_a_force_pushed_id_sent_is_answered_sent(shop: Shop):
    held_and_sealed(shop, "1001")
    sent_whole(shop, deliveries(shop, "live")["crm"])
    started = force_pushed(shop, "1001", routes=("crm",))
    seal_every_slice(shop)

    sent_whole(shop, deliveries(shop, "forced")["crm"])

    [answer] = sync_answers(shop.store, operator(shop.tenant), fetched(shop), started.id).answers
    assert answer.routes == (RouteAnswer("crm", "sent"),)


def shop_state(shop: Shop, delivery_id: UUID) -> str:
    with shop.store.transaction(shop.tenant) as tx:
        return ledger.read(tx, delivery_id).state


def test_an_id_found_unchanged_without_a_force_push_goes_nowhere(shop: Shop):
    held_and_sealed(shop, "1001")

    started = synced(shop, "1001")
    seal_every_slice(shop)

    [answer] = sync_answers(shop.store, operator(shop.tenant), fetched(shop), started.id).answers
    assert (answer.answer, answer.is_forced, answer.routes) == ("unchanged", False, ())


# -- answers before a seal, or without one ----------------------------------------------------------


@pytest.fixture
def orders(store: Store, tenant: Context, set_setting: SetSetting) -> PushedCatalog:
    """A dataset of trigger events with two routes, its flow switched on."""
    catalog = a_pushed_catalog(store, tenant, event_kind="trigger", routes=("warehouse", "crm"))
    set_setting(tenant, catalog.flows["orders-copy"], "on", "on")
    return catalog


def asked(store: Store, tenant: Context, catalog: PushedCatalog, *ids: str, force: bool = False) -> UUID:
    return sync_records(store, operator(tenant), SyncAsked(catalog.dataset, list(ids), force=force)).id


def answer_of(store: Store, tenant: Context, catalog: PushedCatalog, request_id: UUID) -> IdAnswer:
    [answer] = sync_answers(store, operator(tenant), catalog.dataset, request_id).answers
    return answer


def test_an_id_not_yet_sealed_waits_for_the_source(store: Store, tenant: Context, orders: PushedCatalog):
    request_id = asked(store, tenant, orders, "1001")

    found = sync_answers(store, operator(tenant), orders.dataset, request_id)

    assert (found.answers[0].answer, found.answers[0].why, found.is_waiting) == ("waiting", BEING_ASKED, True)


def test_an_id_waits_for_its_flow_switched_off(store: Store, tenant: Context):
    catalog = a_pushed_catalog(store, tenant, event_kind="trigger")
    request_id = asked(store, tenant, catalog, "1001")

    assert answer_of(store, tenant, catalog, request_id).why == FLOW_OFF


def test_an_id_whose_source_failed_waits_for_its_next_try(
    store: Store, tenant: Context, orders: PushedCatalog, database_url: str
):
    request_id = asked(store, tenant, orders, "1001")
    at = datetime(2026, 12, 28, 10, 5, tzinfo=UTC)
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "UPDATE fcon.inbox_event SET tries = 1, not_before = %s WHERE sync_request_id = %s", (at, request_id)
        )

    answer = answer_of(store, tenant, orders, request_id)

    assert (answer.why, answer.next_try_at) == ("the source failed, tried again at 2026-12-28 10:05 UTC", at)


def test_an_id_set_aside_says_why(store: Store, tenant: Context, orders: PushedCatalog, database_url: str):
    request_id = asked(store, tenant, orders, "1001")
    with psycopg.connect(database_url) as connection:
        connection.execute("UPDATE fcon.inbox_event SET state = 'set_aside' WHERE sync_request_id = %s", (request_id,))
    with store.transaction(tenant) as tx:
        set_aside(tx, orders.dataset_id, "1001", ("fetch_failed", "the shop's system is down"))

    answer = answer_of(store, tenant, orders, request_id)

    assert (answer.answer, answer.why) == ("set_aside", "the shop's system is down")


def test_a_sync_says_when_it_was_asked_and_by_whom(store: Store, tenant: Context, orders: PushedCatalog):
    request_id = asked(store, tenant, orders, "1001")

    found = sync_answers(store, operator(tenant), orders.dataset, request_id)

    assert (found.id, found.dataset, found.asked_by) == (request_id, orders.dataset, tenant.actor)


def test_a_viewer_may_not_read_a_syncs_answers(store: Store, tenant: Context, orders: PushedCatalog):
    request_id = asked(store, tenant, orders, "1001")

    with pytest.raises(NotAllowedError):
        sync_answers(store, Caller(tenant, Role.VIEWER), orders.dataset, request_id)


def test_a_sync_of_another_dataset_is_not_found(store: Store, tenant: Context, orders: PushedCatalog):
    other = a_pushed_catalog(store, tenant, event_kind="trigger")
    request_id = asked(store, tenant, orders, "1001")

    with pytest.raises(LookupError):
        sync_answers(store, operator(tenant), other.dataset, request_id)


def test_an_unknown_dataset_is_not_found(store: Store, tenant: Context):
    with pytest.raises(LookupError):
        sync_answers(store, operator(tenant), "shop.nothing", new_id())


def test_recent_syncs_are_newest_first_their_answers_counted(store: Store, tenant: Context, orders: PushedCatalog):
    first = asked(store, tenant, orders, "1001")
    second = asked(store, tenant, orders, "1002", "1003", force=True)

    found = recent_syncs(store, operator(tenant), orders.dataset)

    assert [(each.id, each.ids, each.is_force, each.routes, each.counts) for each in found] == [
        (second, ("1002", "1003"), True, ("crm", "warehouse"), (("waiting", 2),)),
        (first, ("1001",), False, (), (("waiting", 1),)),
    ]


def test_recent_syncs_are_the_latest_only(store: Store, tenant: Context, orders: PushedCatalog):
    asked(store, tenant, orders, "1001")
    latest = asked(store, tenant, orders, "1002")

    assert [each.id for each in recent_syncs(store, operator(tenant), orders.dataset, limit=1)] == [latest]
