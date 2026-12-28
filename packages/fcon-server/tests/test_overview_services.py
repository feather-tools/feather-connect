"""What the pages under Overview read besides the counts (dashboard-pages): the picture's entries, the search, budgets, periods, attention.

Each in the caller's tenant alone. The search finds only what the caller's role may open, records
by their whole key, and never a value of one. The budgets name who uses each and what waits for it.
Periods come newest first, a page at a time. What needs a look is counted now.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

import psycopg
import pytest
from overview_kit import DAY, Shop, a_period, a_shop, declare
from psycopg.types.json import Jsonb
from server_kit import DATASET_DEFINITION, an_order

from fcon_server.dashboard import search as search_module
from fcon_server.dashboard.attention import Attention, attention
from fcon_server.dashboard.budgets import User, budgets_shown
from fcon_server.dashboard.picture import DESTINATIONS, FLOWS, ROUTES, SOURCES, picture
from fcon_server.dashboard.search import LONGEST_SEARCH, MOST_FOUND, Found, FoundRecord, search
from fcon_server.data.masking import HIDDEN
from fcon_server.data.sealing import NOT_THERE, SET_ASIDE
from fcon_server.events.periods import PAGE, periods_page
from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.tables import BUDGET
from fcon_server.store.transaction import Store
from fcon_server.users.audit_log import audit_record
from fcon_server.users.rights import Caller, Role

pytestmark = pytest.mark.database


@dataclass(frozen=True)
class _Id:
    id: UUID


@pytest.fixture
def shop(store: Store, tenant: Context) -> Shop:
    return a_shop(store, tenant)


@pytest.fixture
def viewer(tenant: Context) -> Caller:
    return Caller(tenant, Role.VIEWER)


@pytest.fixture
def operator(tenant: Context) -> Caller:
    return Caller(tenant, Role.OPERATOR)


@pytest.fixture
def stranger(new_tenant: Callable[[], Context]) -> Caller:
    """An administrator of another tenant."""
    return Caller(new_tenant(), Role.ADMINISTRATOR)


# -- the picture -------------------------------------------------------------------------------


@pytest.mark.usefixtures("shop")
def test_the_picture_of_the_code_and_its_open_work(store: Store, viewer: Caller):
    drawn = picture(store, viewer, SystemClock().now())

    by_column = {column: [each.name for each in drawn.boxes if each.column == column] for column in range(5)}
    assert by_column[SOURCES] == ["shop"]
    assert by_column[FLOWS] == ["shop.daily-report", "shop.orders-to-warehouse"]
    assert by_column[DESTINATIONS] == ["CsvFolder", "warehouse"]
    work = {each.name: (each.work.waiting, each.work.set_aside) for each in drawn.boxes if each.column == ROUTES}
    assert work == {"shop.report-folder": (1, 0), "shop.warehouse": (0, 1)}


def test_an_operators_switch_and_pause_win_over_the_codes(
    store: Store, tenant: Context, viewer: Caller, shop: Shop, set_setting: Callable[[Context, object, str, str], None]
):
    set_setting(tenant, shop.flow_id, "on", "off")
    set_setting(tenant, shop.warehouse.route_id, "paused-until", "2099-01-01T00:00:00+00:00")

    drawn = {each.id: each for each in picture(store, viewer, SystemClock().now()).boxes}

    assert not drawn[FLOWS, "shop.orders-to-warehouse"].is_on
    assert drawn[ROUTES, "shop.warehouse"].paused_until is not None


@pytest.mark.usefixtures("shop")
def test_another_tenants_flows_are_not_drawn(store: Store, stranger: Caller):
    assert picture(store, stranger, SystemClock().now()).boxes == ()


# -- the search --------------------------------------------------------------------------------


def found_names(found: Found) -> list[tuple[str, str]]:
    return [(each.kind, each.name) for each in found.names]


@pytest.mark.usefixtures("shop")
def test_names_are_found_by_a_part_in_any_case(store: Store, operator: Caller):
    assert found_names(search(store, operator, " WareHouse ")) == [
        ("flow", "shop.orders-to-warehouse"),
        ("route", "shop.warehouse"),
        ("connection", "warehouse"),
    ]


@pytest.mark.usefixtures("shop")
def test_a_viewer_finds_only_what_they_may_open(store: Store, viewer: Caller):
    assert found_names(search(store, viewer, "shop")) == [
        ("dataset", "shop.order-lines"),
        ("dataset", "shop.orders"),
    ]
    assert found_names(search(store, viewer, "ware")) == []


@pytest.mark.usefixtures("shop")
def test_a_record_is_found_by_its_whole_key_alone(store: Store, viewer: Caller):
    assert search(store, viewer, "1002").records == (FoundRecord("shop.orders", "1002", "18 Oct 2026", 1, True),)
    assert search(store, viewer, "100").records == ()


def test_a_deleted_record_is_found_as_deleted(store: Store, viewer: Caller, shop: Shop):
    shop.warehouse.read_in(an_order(1001), an_order(1003), slices=[{"day": "2026-10-18"}])

    [found] = search(store, viewer, "1002").records

    assert (found.version, found.is_present) == (2, False)


@pytest.mark.usefixtures("shop")
def test_a_record_never_held_is_not_found(store: Store, viewer: Caller, database_url: str):
    with psycopg.connect(database_url) as connection:  # as a seal notes a "gone" for a key never held
        connection.execute(
            "INSERT INTO fcon.record_state (tenant_id, id, dataset_id, key, partition_id, fingerprint,"
            " changed_version_id, is_present, created_at, created_by, updated_at, updated_by, row_version)"
            " SELECT tenant_id, gen_random_uuid(), dataset_id, '2002', partition_id, %(none)s, %(not_there)s, false,"
            " created_at, created_by, updated_at, updated_by, 1 FROM fcon.record_state"
            " WHERE tenant_id = %(tenant_id)s AND key = '1002'",
            {"none": SET_ASIDE, "not_there": NOT_THERE, "tenant_id": viewer.context.tenant_id},
        )

    assert search(store, viewer, "2002").records == ()


@pytest.mark.usefixtures("shop")
@pytest.mark.parametrize("typed", ["", "   ", "o" * (LONGEST_SEARCH + 1), "ord\x1bers", "10\x0002"])
def test_a_search_with_nothing_to_look_for_finds_nothing(store: Store, operator: Caller, typed: str):
    assert search(store, operator, typed) == Found()


def test_no_more_names_of_a_kind_than_are_shown(store: Store, tenant: Context, viewer: Caller):
    declare(store, tenant, "more", {("dataset", f"more.set-{number:02}"): {} for number in range(MOST_FOUND + 1)})

    found = search(store, viewer, "more.")

    assert (len(found.names), found.is_cut) == (MOST_FOUND, True)


@pytest.mark.usefixtures("shop")
def test_more_records_of_a_key_than_are_shown_say_so(store: Store, viewer: Caller, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(search_module, "MOST_FOUND", 0)

    found = search(store, viewer, "1002")

    assert (found.records, found.is_cut) == ((), True)


@pytest.mark.usefixtures("shop")
def test_another_tenants_names_and_records_are_not_found(store: Store, stranger: Caller):
    assert (search(store, stranger, "shop"), search(store, stranger, "1002")) == (Found(), Found())


@pytest.mark.parametrize(("named_personal", "is_hidden"), [(["customer"], True), ([], False)], ids=["personal", "not"])
def test_a_split_value_is_hidden_when_a_dataset_waited_for_names_a_personal_field(
    store: Store, tenant: Context, viewer: Caller, named_personal: list[str], is_hidden: bool
):
    ready = {"datasets": [{"dataset": "crm.people", "route": None}], "period": "day", "split": "who"}
    people = {**DATASET_DEFINITION, "personal": named_personal}
    _, report = declare(
        store, tenant, "crm", {("dataset", "crm.people"): people, ("flow", "crm.report"): {"ready": ready}}
    )
    waits = Jsonb(["crm.people", "who Asha Rao to be a row of the flow's table of slices"])
    a_period(store, tenant, report, DAY, split_value="Asha Rao", waiting_for=waits)

    [found] = periods_page(store, viewer, "crm.report").periods

    shown = HIDDEN if is_hidden else "Asha Rao"
    assert (found.split_value, found.waiting_for) == (
        shown,
        ["crm.people", f"who {shown} to be a row of the flow's table of slices"],
    )


def test_a_periods_split_value_is_never_shown_in_the_audit_log(store: Store, tenant: Context):
    [flow] = declare(store, tenant, "crm", {("flow", "crm.report"): {}})
    a_period(store, tenant, flow, DAY, split_value="Asha Rao", waiting_for=Jsonb(["who Asha Rao to be a row"]))
    admin = Caller(tenant, Role.ADMINISTRATOR)
    with store.transaction(tenant) as tx:
        [record] = tx.fetch_all(
            _Id,
            "SELECT id FROM fcon.audit WHERE tenant_id = %(tenant_id)s AND table_name = 'fcon.readiness_period'",
            {},
        )

    shown = audit_record(store, admin, record.id)

    assert "Asha" not in repr(shown)


# -- the budgets -------------------------------------------------------------------------------


@pytest.mark.usefixtures("shop")
def test_a_budget_with_its_use_its_users_and_what_waits(store: Store, tenant: Context, viewer: Caller):
    with store.transaction(tenant) as tx:
        tx.insert(BUDGET, {"name": "unused", "per_day": 5})

    by_name = {each.budget.name: each for each in budgets_shown(store, viewer)}

    used = by_name["shop-api"]
    assert used.users == (User("dataset", "shop.order-lines"), User("dataset", "shop.orders"))
    assert (used.connections, used.tasks_waiting) == (("shop",), 1)
    assert [(each.length, each.used) for each in used.budget.windows] == [("day", 100)]
    assert (by_name["unused"].users, by_name["unused"].connections, by_name["unused"].tasks_waiting) == ((), (), 0)


@pytest.mark.usefixtures("shop")
def test_another_tenants_budgets_are_not_shown(store: Store, stranger: Caller):
    assert budgets_shown(store, stranger) == []


# -- the periods -------------------------------------------------------------------------------


def test_the_periods_of_every_flow_that_waits_newest_first(store: Store, tenant: Context, viewer: Caller, shop: Shop):
    a_period(store, tenant, shop.report_id, DAY + timedelta(days=1), waiting_for=Jsonb(["shop.orders"]))

    found = periods_page(store, viewer)

    assert [(each.starts_at, each.waiting_for) for each in found.periods] == [
        (DAY + timedelta(days=1), ["shop.orders"]),
        (DAY, ["shop.order-lines"]),
    ]
    assert (found.older, found.flows) == (None, ("shop.daily-report",))


@pytest.mark.usefixtures("shop")
def test_the_periods_of_one_flow(store: Store, viewer: Caller):
    assert [each.flow for each in periods_page(store, viewer, "shop.daily-report").periods] == ["shop.daily-report"]
    assert periods_page(store, viewer, "shop.orders-to-warehouse").periods == ()


def test_periods_come_a_page_at_a_time(store: Store, tenant: Context, viewer: Caller, shop: Shop):
    for number in range(1, PAGE + 1):
        a_period(store, tenant, shop.report_id, DAY + timedelta(days=number))

    newest = periods_page(store, viewer)
    older = periods_page(store, viewer, before=newest.older)

    assert (len(newest.periods), newest.periods[0].starts_at) == (PAGE, DAY + timedelta(days=PAGE))
    assert ([each.starts_at for each in older.periods], older.older) == ([DAY], None)


@pytest.mark.usefixtures("shop")
def test_another_tenants_periods_are_not_shown(store: Store, stranger: Caller):
    found = periods_page(store, stranger)

    assert (found.periods, found.flows) == ((), ())


# -- what needs a look -------------------------------------------------------------------------


def test_what_needs_a_look(store: Store, viewer: Caller, shop: Shop):
    held = shop.warehouse.seal(an_order(1004, day="2026-10-19"))
    failed = shop.warehouse.seal(an_order(1005, day="2026-10-20"))
    shop.warehouse.hold_whole(held)
    shop.warehouse.move(failed, "applying", "failed")

    assert attention(store, viewer) == Attention(failed=1, set_aside=1, held=1, flows_waiting=1)


@pytest.mark.usefixtures("shop")
def test_another_tenants_work_needs_no_look_here(store: Store, stranger: Caller):
    assert attention(store, stranger) == Attention()
