"""The routes, their deliveries and their set-aside records as the dashboard lists them (dashboard-pages, #174)."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import timedelta
from uuid import UUID

import pytest
from server_kit import Ledger, a_catalog, an_order

from fcon_server.catalog.known_settings import Kind
from fcon_server.catalog.operator_settings import set_setting
from fcon_server.dashboard.paging import Key
from fcon_server.delivery import browsing, recording, sending
from fcon_server.delivery.browsing import Narrowed
from fcon_server.store.context import Context
from fcon_server.store.errors import NotFoundError
from fcon_server.store.tables import SET_ASIDE_RECORD
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Caller, NotAllowedError, Role

pytestmark = pytest.mark.database


@dataclass(frozen=True)
class Shop:
    """A tenant of its own with the route `erp` (and others asked for) of a dataset by day."""

    store: Store
    context: Context
    dataset_id: UUID
    routes: Mapping[str, UUID]
    package: str

    @property
    def operator(self) -> Caller:
        return Caller(self.context, Role.OPERATOR)

    def ledger(self, route: str = "erp") -> Ledger:
        return Ledger(self.store, self.context, self.dataset_id, self.routes[route])

    def name(self, route: str = "erp") -> str:
        return f"{self.package}.{route}"

    def set(self, setting: str, value: str, route: str = "erp") -> None:
        set_setting(self.store, self.operator, self.name(route), setting, value, protected=False, kind=Kind.ROUTE)


@dataclass(frozen=True)
class _Name:
    name: str


@pytest.fixture
def shop(store: Store, new_tenant: Callable[[], Context]) -> Shop:
    context = new_tenant()
    items: dict[str, Mapping[str, object]] = {
        "erp": {"destination": {"class": "shop.Erp", "connection": "erp"}},
        "lake": {},
    }
    dataset_id, routes = a_catalog(store, context, items)
    with store.transaction(context) as tx:
        named = tx.fetch_one(
            _Name,
            "SELECT name FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": dataset_id},
        )
    assert named is not None
    return Shop(store, context, dataset_id, routes, named.name.split(".")[0])


def answer(ledger: Ledger, delivery_id: UUID, *refused: str) -> None:
    """Sends the delivery, the destination refusing the records of these keys."""
    attempt = ledger.started(delivery_id)

    def send(tx: Transaction) -> None:
        for block in sending.blocks_to_send(tx, attempt):
            answers = [
                recording.Answer.to(each, "refused", reason=f"no customer of {each.key}")
                if each.key in refused
                else recording.Answer.to(each, "applied", dest_id=f"E-{each.key}")
                for each in sending.block_changes(tx, attempt, block.number).changes
            ]
            recording.block_done(tx, attempt, block.number, answers)
        recording.finish(tx, attempt)

    ledger.run(send)


def fail(ledger: Ledger, delivery_id: UUID, message: str) -> None:
    """Tries the delivery once, which fails for good, saying `message`."""
    attempt = ledger.started(delivery_id)
    ledger.run(lambda tx: recording.fail(tx, attempt, "lasting", message))


# -- the routes --------------------------------------------------------------------------------


def test_a_route_shows_where_it_goes_its_open_work_and_its_last_delivery(shop: Shop):
    erp = shop.ledger()
    answer(erp, erp.seal(an_order(1001), an_order(1002)), "1002")
    fail(erp, erp.seal(an_order(1003, day="2026-10-19")), "no answer")
    last = erp.seal(an_order(1003, day="2026-10-19", amount="12.00"))

    found = browsing.routes_page(shop.store, shop.operator)

    assert [each.entry.name for each in found.routes] == [shop.name("erp"), shop.name("lake")]
    [shown, lake] = found.routes
    assert (shown.dataset, shown.destination, shown.flow) == (
        f"{shop.package}.orders",
        "erp",
        f"{shop.package}.orders-copy",
    )
    assert (shown.open.waiting, shown.open.failed, shown.open.holds, shown.open.set_aside) == (1, 1, 0, 1)
    assert shown.last is not None and (shown.last.id, shown.last.state) == (last, "waiting")
    assert (lake.destination, lake.open.waiting, found.after) == (None, 3, None)


def test_a_route_never_delivered_to_has_no_last_delivery(shop: Shop):
    assert browsing.show_route(shop.store, shop.operator, shop.name()).last is None


def test_a_hold_that_waits_is_counted(shop: Shop):
    erp = shop.ledger()
    erp.hold_whole(erp.seal(an_order(1001)))

    assert browsing.show_route(shop.store, shop.operator, shop.name()).open.holds == 1


def test_a_route_is_on_paused_until_its_pause_ends_or_off(shop: Shop):
    def stands() -> tuple[bool, bool]:
        shown = browsing.show_route(shop.store, shop.operator, shop.name())
        return shown.is_on, shown.paused_until is not None

    as_made = stands()
    now = shop.ledger().run(lambda tx: tx.now())
    shop.set("paused-until", (now + timedelta(hours=1)).isoformat())
    paused = stands()
    shop.set("paused-until", (now - timedelta(hours=1)).isoformat())
    over = stands()
    shop.set("on", "off")

    assert (as_made, paused, over, stands()) == ((True, False), (True, True), (True, False), (False, False))


def test_the_routes_come_a_page_at_a_time(shop: Shop, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(browsing, "PAGE", 1)

    first = browsing.routes_page(shop.store, shop.operator)
    second = browsing.routes_page(shop.store, shop.operator, first.after)

    assert ([each.entry.name for each in first.routes], first.after) == ([shop.name("erp")], shop.name("erp"))
    assert ([each.entry.name for each in second.routes], second.after) == ([shop.name("lake")], None)


def test_a_viewer_is_refused_the_routes(shop: Shop):
    viewer = replace(shop.operator, role=Role.VIEWER)

    for look in (
        lambda: browsing.routes_page(shop.store, viewer),
        lambda: browsing.show_route(shop.store, viewer, shop.name()),
        lambda: browsing.route_deliveries(shop.store, viewer, shop.name()),
        lambda: browsing.route_errors(shop.store, viewer, shop.name()),
        lambda: browsing.set_aside_page(shop.store, viewer, shop.name()),
    ):
        with pytest.raises(NotAllowedError):
            look()


def test_another_tenants_route_is_not_found(shop: Shop, new_tenant: Callable[[], Context]):
    other = Caller(new_tenant(), Role.OPERATOR)

    assert browsing.routes_page(shop.store, other).routes == ()
    for look in (browsing.show_route, browsing.route_deliveries, browsing.route_errors, browsing.set_aside_page):
        with pytest.raises(NotFoundError):
            look(shop.store, other, shop.name())


# -- a route's deliveries ----------------------------------------------------------------------


def test_a_routes_deliveries_come_newest_first_a_page_at_a_time(shop: Shop, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(browsing, "PAGE", 2)
    erp = shop.ledger()
    made = [erp.seal(an_order(number, day=f"2026-10-1{number}")) for number in (1, 2, 3)]
    answer(erp, made[2])

    first = browsing.route_deliveries(shop.store, shop.operator, shop.name())
    second = browsing.route_deliveries(shop.store, shop.operator, shop.name(), before=first.older)

    assert [each.id for each in first.deliveries] == [made[2], made[1]]
    assert ([each.id for each in second.deliveries], second.older) == ([made[0]], None)
    newest = first.deliveries[0]
    assert (newest.slice, newest.version, newest.kind, newest.state, newest.counts.applied, newest.tries) == (
        "13 Oct 2026",
        1,
        "live",
        "applied",
        1,
        1,
    )


def test_a_routes_deliveries_narrow_to_a_state(shop: Shop):
    erp = shop.ledger()
    failed = erp.seal(an_order(1, day="2026-10-11"))
    fail(erp, failed, "no answer")
    erp.seal(an_order(2, day="2026-10-12"))

    found = browsing.route_deliveries(shop.store, shop.operator, shop.name(), Narrowed(state="failed"))

    assert [(each.id, each.error) for each in found.deliveries] == [(failed, "no answer")]


def test_failed_deliveries_are_grouped_by_their_last_attempts_error(shop: Shop):
    erp = shop.ledger()
    days = [f"2026-10-1{number}" for number in range(1, 5)]
    failed = [erp.seal(an_order(number, day=day)) for number, day in enumerate(days)]
    for delivery_id, message in zip(failed, ["no answer", "no answer", "wrong key"], strict=False):
        fail(erp, delivery_id, message)

    groups = browsing.route_errors(shop.store, shop.operator, shop.name())
    of_first = browsing.route_deliveries(shop.store, shop.operator, shop.name(), Narrowed(error=groups[0].id))

    assert [(group.message, group.deliveries) for group in groups] == [("no answer", 2), ("wrong key", 1)]
    assert [each.id for each in of_first.deliveries] == [failed[1], failed[0]]
    assert groups[0].newest == of_first.deliveries[0].made_at


def test_a_held_delivery_says_why_it_waits(shop: Shop):
    erp = shop.ledger()
    erp.hold_whole(erp.seal(an_order(1001)))

    [shown] = browsing.route_deliveries(shop.store, shop.operator, shop.name()).deliveries

    assert (shown.state, shown.reason) == ("held", "every delivery needs approval")


# -- set-aside records -------------------------------------------------------------------------


def test_a_routes_set_aside_records_come_newest_first_with_their_slice(shop: Shop, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(browsing, "PAGE", 1)
    erp = shop.ledger()
    answer(erp, erp.seal(an_order(1001)), "1001")
    answer(erp, erp.seal(an_order(1002, day="2026-10-19")), "1002")

    first = browsing.set_aside_page(shop.store, shop.operator, shop.name())
    second = browsing.set_aside_page(shop.store, shop.operator, shop.name(), before=first.older)

    [newest] = first.records
    assert (newest.key, newest.slice, newest.reason, newest.state, newest.has_route) == (
        "1002",
        "19 Oct 2026",
        "no customer of 1002",
        "open",
        True,
    )
    assert ([each.key for each in second.records], second.older) == (["1001"], None)


def test_records_set_aside_at_read_are_listed_on_each_route_and_have_none(shop: Shop):
    def at_read(tx: Transaction) -> None:
        values = {"dataset_id": shop.dataset_id, "block_number": 0, "row_index": 0, "key": "1009"}
        tx.insert(SET_ASIDE_RECORD, {**values, "reason_kind": "invalid", "reason": "no date", "state": "open"})

    shop.ledger().run(at_read)

    [shown] = browsing.set_aside_page(shop.store, shop.operator, shop.name("lake")).records

    assert (shown.key, shown.slice, shown.partition_id, shown.has_route) == ("1009", None, None, False)


def test_set_aside_records_narrow_to_a_state(shop: Shop):
    erp = shop.ledger()
    answer(erp, erp.seal(an_order(1001)), "1001")

    def keys(state: str) -> list[str]:
        found = browsing.set_aside_page(shop.store, shop.operator, shop.name(), Narrowed(state=state))
        return [each.key for each in found.records]

    assert (keys("open"), keys("dismissed")) == (["1001"], [])


def test_a_key_carried_in_an_address_reads_back(shop: Shop):
    """A page's end is a time and an id, as the runs' is."""
    erp = shop.ledger()
    erp.seal(an_order(1001))
    [shown] = browsing.route_deliveries(shop.store, shop.operator, shop.name()).deliveries

    after = browsing.route_deliveries(shop.store, shop.operator, shop.name(), before=Key(shown.made_at, shown.id))

    assert after.deliveries == ()
