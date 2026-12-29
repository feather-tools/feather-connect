"""The operator's settings (design decisions 5 to 9): the value in force, setting and clearing it.

The operator's value is in force, else the code's, else the product's default. A value is set
only to one of its type, only on an entry the code still declares, and, in a protected
environment, only with a reason; every change and every refusal is audited.
"""

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest

from fcon_server.catalog.approval_settings import LooserThanRequiredError
from fcon_server.catalog.definitions import PackageDefinitions, read_definitions
from fcon_server.catalog.known_settings import BadValueError, DecidedByCodeError, Kind, UnknownSettingError
from fcon_server.catalog.operator_settings import (
    DeclaresNoComparisonError,
    InForce,
    Layer,
    NeedsAReasonError,
    NoSuchEntryError,
    NotInCodeError,
    OperatorValue,
    WaitsForAnOffFlowError,
    clear_setting,
    effective_settings,
    list_operator_values,
    set_setting,
)
from fcon_server.catalog.recording import record
from fcon_server.store.clock import FixedClock
from fcon_server.store.context import Context
from fcon_server.store.errors import ChangedBySomeoneElseError
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import ConnectionSource, Store
from fcon_server.users.rights import Caller, NotAllowedError, Role

pytestmark = pytest.mark.database

ORDERS = "shop-flows.orders"
AT = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)  # in a month the audit log has


def shop(version: str = "1.0", **groups: list[dict[str, Any]]) -> PackageDefinitions:
    """The contract's example package version, its dataset's code giving a look-back of 1d."""
    data: dict[str, Any] = {
        "package": "shop-flows",
        "version": version,
        "flows": [{"name": "shop-flows.daily"}],
        "datasets": [{"name": ORDERS, "key": ["order_id"], "settings": {"look-back": "1d", "batch-size": 5000}}],
        "routes": [{"name": "shop-flows.orders-to-crm", "dataset": ORDERS}],
    }
    return read_definitions(data | groups)


@pytest.fixture
def clocked(store_source: ConnectionSource) -> Store:
    """The store on the session's database, its clock fixed at AT."""
    return Store(store_source, FixedClock(AT), new_id)


@pytest.fixture
def recorded(clocked: Store, tenant: Context) -> Context:
    """A tenant where shop-flows 1.0 has been recorded."""
    record(clocked, Caller(tenant, Role.OPERATOR), shop())
    return tenant


def operator(context: Context, reason: str | None = None) -> Caller:
    return Caller(replace(context, reason=reason), Role.OPERATOR)


def viewer(context: Context) -> Caller:
    return Caller(context, Role.VIEWER)


def in_force(store: Store, context: Context, setting: str, name: str = ORDERS) -> InForce:
    shown = effective_settings(store, viewer(context), name)
    return next(each for each in shown.settings if each.setting == setting)


def audit(database_url: str, context: Context, action: str) -> list[tuple[Any, ...]]:
    with psycopg.connect(database_url) as connection:
        return connection.execute(
            "SELECT row_key, created_by, reason, after->>'setting', after->>'value' FROM fcon.audit"
            " WHERE tenant_id = %s AND table_name = 'fcon.operator_setting' AND action = %s ORDER BY created_at, id",
            (context.tenant_id, action),
        ).fetchall()


def writes(database_url: str, context: Context) -> int:
    with psycopg.connect(database_url) as connection:
        row = connection.execute(
            "SELECT count(*) FROM fcon.audit WHERE tenant_id = %s AND action <> 'refused'", (context.tenant_id,)
        ).fetchone()
    assert row is not None
    return int(row[0])


# -- the value in force -----------------------------------------------------


def test_the_entry_is_shown_with_its_kind_and_package_version(clocked: Store, recorded: Context):
    shown = effective_settings(clocked, viewer(recorded), ORDERS)

    assert (shown.name, shown.kind, shown.package, shown.version, shown.is_in_code) == (
        ORDERS,
        Kind.DATASET,
        "shop-flows",
        "1.0",
        True,
    )


def test_every_setting_of_the_kind_is_shown_in_the_lists_order(clocked: Store, recorded: Context):
    shown = effective_settings(clocked, viewer(recorded), ORDERS)

    assert [each.setting for each in shown.settings][:3] == ["look-back", "full-comparison-schedule", "batch-size"]


def test_the_codes_value_is_in_force_without_an_operator_value(clocked: Store, recorded: Context):
    assert in_force(clocked, recorded, "look-back") == InForce("look-back", "1d", Layer.CODE)


def test_the_products_default_is_in_force_without_a_value_in_the_code(clocked: Store, recorded: Context):
    assert in_force(clocked, recorded, "tries") == InForce("tries", "6", Layer.DEFAULT)


def test_the_operators_value_is_in_force_with_who_set_it_and_when(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded), ORDERS, "look-back", "3d", protected=False)

    code = InForce("look-back", "1d", Layer.CODE)
    assert in_force(clocked, recorded, "look-back") == InForce(
        "look-back", "3d", Layer.OPERATOR, "system:test", AT, below=code, read_version=1
    )


def test_the_latest_versions_code_value_is_in_force(clocked: Store, recorded: Context):
    record(
        clocked,
        Caller(recorded, Role.OPERATOR),
        shop("1.1", datasets=[{"name": ORDERS, "settings": {"look-back": "2d"}}]),
    )

    assert in_force(clocked, recorded, "look-back").value == "2d"


def test_an_unknown_name_has_no_settings(clocked: Store, recorded: Context):
    with pytest.raises(NoSuchEntryError):
        effective_settings(clocked, viewer(recorded), "shop-flows.nope")


def test_another_tenants_entry_is_unknown(clocked: Store, recorded: Context, new_tenant: Any):
    with pytest.raises(NoSuchEntryError):
        effective_settings(clocked, viewer(new_tenant()), ORDERS)


def test_an_entry_no_longer_in_the_code_says_so(clocked: Store, recorded: Context):
    record(clocked, Caller(recorded, Role.OPERATOR), shop("2.0", datasets=[]))

    shown = effective_settings(clocked, viewer(recorded), ORDERS)

    assert (shown.is_in_code, shown.version) == (False, "1.0")


# -- setting a value ----------------------------------------------------------


def test_a_value_is_set_in_its_canonical_spelling(clocked: Store, recorded: Context):
    changed = set_setting(clocked, operator(recorded), ORDERS, "look-back", " 03d ", protected=False)

    assert (changed.value, changed.already) == ("3d", False)


def test_a_set_is_audited_with_its_reason(clocked: Store, recorded: Context, database_url: str):
    set_setting(clocked, operator(recorded, "the source is late"), ORDERS, "look-back", "3d", protected=False)

    assert [row[1:] for row in audit(database_url, recorded, "insert")] == [
        ("system:test", "the source is late", "look-back", "3d")
    ]


def test_setting_it_again_updates_the_same_row(clocked: Store, recorded: Context, database_url: str):
    set_setting(clocked, operator(recorded), ORDERS, "look-back", "3d", protected=False)

    set_setting(clocked, operator(recorded), ORDERS, "look-back", "4d", protected=False)

    assert [row[4] for row in audit(database_url, recorded, "update")] == ["4d"]


def test_the_same_value_again_is_already_set_and_writes_nothing(clocked: Store, recorded: Context, database_url: str):
    set_setting(clocked, operator(recorded), ORDERS, "look-back", "3d", protected=False)
    before = writes(database_url, recorded)

    changed = set_setting(clocked, operator(recorded), ORDERS, "look-back", "3d", protected=False)

    assert (changed.already, writes(database_url, recorded)) == (True, before)


def test_a_wrong_value_is_refused(clocked: Store, recorded: Context):
    with pytest.raises(BadValueError):
        set_setting(clocked, operator(recorded), ORDERS, "look-back", "three days", protected=False)


def test_a_setting_the_code_decides_is_refused(clocked: Store, recorded: Context):
    with pytest.raises(DecidedByCodeError):
        set_setting(clocked, operator(recorded), ORDERS, "key", "id", protected=False)


def test_a_set_on_an_unknown_name_is_refused(clocked: Store, recorded: Context):
    with pytest.raises(NoSuchEntryError):
        set_setting(clocked, operator(recorded), "shop-flows.nope", "look-back", "3d", protected=False)


def test_a_set_on_a_name_no_longer_in_the_code_is_refused(clocked: Store, recorded: Context):
    record(clocked, Caller(recorded, Role.OPERATOR), shop("2.0", datasets=[]))

    with pytest.raises(NotInCodeError):
        set_setting(clocked, operator(recorded), ORDERS, "look-back", "3d", protected=False)


@pytest.mark.parametrize(
    ("name", "setting", "value", "refused"),
    [
        (ORDERS, "look-back", "three days", "'three days' is not a look-back."),
        (ORDERS, "key", "id", "the key of a dataset is decided by the code."),
        (ORDERS, "colour", "red", "a dataset has no setting named colour."),
        ("shop-flows.nope", "look-back", "3d", "no flow, dataset or route is named shop-flows.nope."),
    ],
)
def test_a_refused_set_is_audited(  # the fixtures, and one refusal's four facts
    clocked: Store, recorded: Context, database_url: str, name: str, setting: str, value: str, refused: str
):
    with pytest.raises(Exception, match="."):
        set_setting(clocked, operator(recorded), name, setting, value, protected=False)

    assert audit(database_url, recorded, "refused") == [(f"{name}/{setting}", "system:test", refused, None, None)]


def test_a_refused_set_on_a_name_no_longer_in_the_code_is_audited(clocked: Store, recorded: Context, database_url: str):
    record(clocked, Caller(recorded, Role.OPERATOR), shop("2.0", datasets=[]))

    with pytest.raises(NotInCodeError):
        set_setting(clocked, operator(recorded), ORDERS, "look-back", "3d", protected=False)

    refused = f"{ORDERS} is no longer in the code; its values can be cleared, not set."
    assert audit(database_url, recorded, "refused") == [(f"{ORDERS}/look-back", "system:test", refused, None, None)]


def test_a_refused_clear_is_audited(clocked: Store, recorded: Context, database_url: str):
    with pytest.raises(UnknownSettingError):
        clear_setting(clocked, operator(recorded), ORDERS, "colour", protected=False)

    refused = "a dataset has no setting named colour."
    assert audit(database_url, recorded, "refused") == [(f"{ORDERS}/colour", "system:test", refused, None, None)]


def test_a_protected_environment_refuses_a_set_without_a_reason(clocked: Store, recorded: Context):
    with pytest.raises(NeedsAReasonError):
        set_setting(clocked, operator(recorded), ORDERS, "look-back", "3d", protected=True)


def test_a_refusal_for_no_reason_writes_nothing(clocked: Store, recorded: Context):
    with pytest.raises(NeedsAReasonError):
        set_setting(clocked, operator(recorded), ORDERS, "look-back", "3d", protected=True)

    assert in_force(clocked, recorded, "look-back").layer is Layer.CODE


def test_a_refusal_for_no_reason_is_audited(clocked: Store, recorded: Context, database_url: str):
    with pytest.raises(NeedsAReasonError):
        set_setting(clocked, operator(recorded), ORDERS, "look-back", "3d", protected=True)

    reason = f"{ORDERS} was not changed: a protected environment needs a reason for every change."
    assert audit(database_url, recorded, "refused") == [(f"{ORDERS}/look-back", "system:test", reason, None, None)]


def test_a_protected_environment_takes_a_set_with_a_reason(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded, "the source is late"), ORDERS, "look-back", "3d", protected=True)

    assert in_force(clocked, recorded, "look-back").value == "3d"


def test_a_viewer_cannot_set_a_value(clocked: Store, recorded: Context):
    with pytest.raises(NotAllowedError):
        set_setting(clocked, viewer(recorded), ORDERS, "look-back", "3d", protected=False)


def test_a_viewers_refused_set_is_audited(clocked: Store, recorded: Context, database_url: str):
    with pytest.raises(NotAllowedError):
        set_setting(clocked, viewer(recorded), ORDERS, "look-back", "3d", protected=False)

    with psycopg.connect(database_url) as connection:
        reasons = connection.execute(
            "SELECT reason FROM fcon.audit WHERE tenant_id = %s AND action = 'refused'", (recorded.tenant_id,)
        ).fetchall()
    assert reasons == [("not allowed to change settings",)]


def test_a_viewer_sees_the_settings(clocked: Store, recorded: Context):
    assert effective_settings(clocked, viewer(recorded), ORDERS).name == ORDERS


# -- at the version read, as a page's form sends it (packages-flows-workers-pages, decision 2) --


def test_a_set_and_a_clear_at_the_version_read_go_through(clocked: Store, recorded: Context):
    caller = operator(recorded)
    set_setting(clocked, caller, ORDERS, "look-back", "3d", protected=False, read_version=0)
    clear_setting(clocked, caller, ORDERS, "look-back", protected=False, read_version=1)
    cleared = in_force(clocked, recorded, "look-back")

    set_setting(clocked, caller, ORDERS, "look-back", "5d", protected=False, read_version=cleared.read_version)

    assert (cleared.value, cleared.read_version) == ("1d", 2)
    assert in_force(clocked, recorded, "look-back").value == "5d"


def test_a_set_of_a_value_someone_else_changed_is_refused(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded), ORDERS, "look-back", "3d", protected=False)

    with pytest.raises(ChangedBySomeoneElseError):
        set_setting(clocked, operator(recorded), ORDERS, "look-back", "5d", protected=False, read_version=0)

    assert in_force(clocked, recorded, "look-back").value == "3d"


def test_a_clear_of_a_value_someone_else_changed_is_refused(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded), ORDERS, "look-back", "3d", protected=False)
    set_setting(clocked, operator(recorded), ORDERS, "look-back", "5d", protected=False)

    with pytest.raises(ChangedBySomeoneElseError):
        clear_setting(clocked, operator(recorded), ORDERS, "look-back", protected=False, read_version=1)

    assert in_force(clocked, recorded, "look-back").value == "5d"


def test_a_change_pressed_twice_is_made_once(clocked: Store, recorded: Context, database_url: str):
    """The second press names the version its page read, before the first moved it."""
    set_setting(clocked, operator(recorded), ORDERS, "look-back", "3d", protected=False, read_version=0)
    before = writes(database_url, recorded)

    again = set_setting(clocked, operator(recorded), ORDERS, "look-back", "3d", protected=False, read_version=0)

    assert (again.already, writes(database_url, recorded)) == (True, before)


def test_two_first_values_at_once_leave_one_row(clocked: Store, recorded: Context, database_url: str):
    """Two presses that arrive together, neither finding a row yet."""

    def press(_press: int) -> bool:
        changed = set_setting(clocked, operator(recorded), ORDERS, "look-back", "3d", protected=False, read_version=0)
        return changed.already

    with ThreadPoolExecutor(8) as threads:
        already = list(threads.map(press, range(8)))

    assert sorted(already) == [False] + [True] * 7
    assert len(audit(database_url, recorded, "insert")) == 1


# -- clearing a value ---------------------------------------------------------


def test_clearing_puts_the_codes_value_back_in_force(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded), ORDERS, "look-back", "3d", protected=False)

    cleared = clear_setting(clocked, operator(recorded), ORDERS, "look-back", protected=False)

    assert (cleared.had_value, cleared.in_force) == (True, InForce("look-back", "1d", Layer.CODE))


def test_clearing_keeps_the_row_with_no_value(clocked: Store, recorded: Context, database_url: str):
    set_setting(clocked, operator(recorded), ORDERS, "look-back", "3d", protected=False)

    clear_setting(clocked, operator(recorded), ORDERS, "look-back", protected=False)

    assert [row[4] for row in audit(database_url, recorded, "update")] == [None]


def test_clearing_without_an_operator_value_writes_nothing(clocked: Store, recorded: Context, database_url: str):
    before = writes(database_url, recorded)

    cleared = clear_setting(clocked, operator(recorded), ORDERS, "tries", protected=False)

    assert (cleared.had_value, cleared.in_force.layer, writes(database_url, recorded)) == (False, Layer.DEFAULT, before)


def test_clearing_twice_finds_no_operator_value(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded), ORDERS, "look-back", "3d", protected=False)
    clear_setting(clocked, operator(recorded), ORDERS, "look-back", protected=False)

    assert clear_setting(clocked, operator(recorded), ORDERS, "look-back", protected=False).had_value is False


def test_a_cleared_value_can_be_set_again(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded), ORDERS, "look-back", "3d", protected=False)
    clear_setting(clocked, operator(recorded), ORDERS, "look-back", protected=False)

    set_setting(clocked, operator(recorded), ORDERS, "look-back", "5d", protected=False)

    assert in_force(clocked, recorded, "look-back").value == "5d"


def test_a_value_can_be_cleared_on_a_name_no_longer_in_the_code(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded), ORDERS, "look-back", "3d", protected=False)
    record(clocked, Caller(recorded, Role.OPERATOR), shop("2.0", datasets=[]))

    assert clear_setting(clocked, operator(recorded), ORDERS, "look-back", protected=False).had_value is True


def test_clearing_an_unknown_setting_is_refused(clocked: Store, recorded: Context):
    with pytest.raises(UnknownSettingError):
        clear_setting(clocked, operator(recorded), ORDERS, "colour", protected=False)


def test_clearing_on_an_unknown_name_is_refused(clocked: Store, recorded: Context):
    with pytest.raises(NoSuchEntryError):
        clear_setting(clocked, operator(recorded), "shop-flows.nope", "look-back", protected=False)


def test_a_protected_environment_refuses_a_clear_without_a_reason(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded, "why"), ORDERS, "look-back", "3d", protected=True)

    with pytest.raises(NeedsAReasonError):
        clear_setting(clocked, operator(recorded), ORDERS, "look-back", protected=True)


def test_a_viewer_cannot_clear_a_value(clocked: Store, recorded: Context):
    with pytest.raises(NotAllowedError):
        clear_setting(clocked, viewer(recorded), ORDERS, "look-back", protected=False)


# -- every operator value -----------------------------------------------------


def test_every_operator_value_is_listed_by_name_then_setting(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded), ORDERS, "look-back", "3d", protected=False)
    set_setting(clocked, operator(recorded), ORDERS, "batch-size", "100", protected=False)
    set_setting(clocked, operator(recorded), "shop-flows.daily", "tries", "5", protected=False)

    assert list_operator_values(clocked, viewer(recorded)) == [
        OperatorValue("shop-flows.daily", "tries", "5", is_in_code=True),
        OperatorValue(ORDERS, "batch-size", "100", is_in_code=True),
        OperatorValue(ORDERS, "look-back", "3d", is_in_code=True),
    ]


def test_a_cleared_value_is_not_listed(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded), ORDERS, "look-back", "3d", protected=False)
    clear_setting(clocked, operator(recorded), ORDERS, "look-back", protected=False)

    assert list_operator_values(clocked, viewer(recorded)) == []


def test_a_value_for_a_name_no_longer_in_the_code_is_listed_flagged(clocked: Store, recorded: Context):
    set_setting(clocked, operator(recorded), ORDERS, "look-back", "3d", protected=False)
    record(clocked, Caller(recorded, Role.OPERATOR), shop("2.0", datasets=[]))

    assert list_operator_values(clocked, viewer(recorded)) == [
        OperatorValue(ORDERS, "look-back", "3d", is_in_code=False)
    ]


def test_another_tenants_values_are_not_listed(clocked: Store, recorded: Context, new_tenant: Any):
    set_setting(clocked, operator(recorded), ORDERS, "look-back", "3d", protected=False)

    assert list_operator_values(clocked, viewer(new_tenant())) == []


def test_a_change_while_a_switch_moves_the_entry_s_version_is_made_after_it(
    clocked: Store, recorded: Context, database_url: str
):
    """The entry is held, then read: read as it is held, it is missed once its version moves."""
    record(clocked, Caller(recorded, Role.OPERATOR), shop("1.1"))
    move = (
        "UPDATE fcon.catalog_entry SET package_version_id = (SELECT id FROM fcon.package_version"
        " WHERE tenant_id = %(tenant)s AND version = '1.0') WHERE tenant_id = %(tenant)s AND name = %(name)s"
    )
    waiting = "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND datname = current_database()"
    with (
        ThreadPoolExecutor(1) as threads,
        psycopg.connect(database_url) as moving,
        psycopg.connect(database_url, autocommit=True) as watching,
    ):
        moving.execute(move, {"tenant": recorded.tenant_id, "name": ORDERS})
        change = threads.submit(
            set_setting, clocked, operator(recorded), ORDERS, "look-back", "3d", protected=False, read_version=0
        )
        while watching.execute(waiting).fetchone() == (0,) and not change.done():
            time.sleep(0.01)
        moving.commit()

        assert not change.result(timeout=10).already


# -- a flow over a table of slices: each row's schedule in force (#94, design decision 5) -----------------

SALES = "shop-flows.sales"


@pytest.fixture
def with_stores(clocked: Store, tenant: Context) -> Context:
    """A tenant where a version with a flow over two stores is recorded: store-01 has a schedule, store-02 none."""
    flow = {
        "name": SALES,
        "settings": {"schedule": "0 6 * * *"},
        "slices": [
            {"values": {"store": "store-01"}, "schedule": "5 * * * *"},
            {"values": {"store": "store-02"}, "schedule": None},
        ],
    }
    record(clocked, Caller(tenant, Role.OPERATOR), shop(flows=[flow]))
    return tenant


def test_each_rows_schedule_in_force_comes_from_the_code(clocked: Store, with_stores: Context):
    shown = effective_settings(clocked, viewer(with_stores), SALES)

    assert shown.slices == (
        InForce("schedule (store-01)", "5 * * * *", Layer.CODE),
        InForce("schedule (store-02)", "0 6 * * *", Layer.CODE),
    )


def test_an_operators_schedule_is_in_force_for_every_row(clocked: Store, with_stores: Context):
    set_setting(clocked, operator(with_stores), SALES, "schedule", "every 15m", protected=False)

    shown = effective_settings(clocked, viewer(with_stores), SALES)

    assert {(each.value, each.layer, each.changed_at) for each in shown.slices} == {("every 15m", Layer.OPERATOR, AT)}


def test_a_flow_without_a_table_shows_no_rows(clocked: Store, recorded: Context):
    assert effective_settings(clocked, viewer(recorded), ORDERS).slices == ()


def test_clearing_an_operators_schedule_gives_each_row_its_codes_schedule_again(clocked: Store, with_stores: Context):
    set_setting(clocked, operator(with_stores), SALES, "schedule", "every 15m", protected=False)

    clear_setting(clocked, operator(with_stores), SALES, "schedule", protected=False)

    assert effective_settings(clocked, viewer(with_stores), SALES).slices == (
        InForce("schedule (store-01)", "5 * * * *", Layer.CODE),
        InForce("schedule (store-02)", "0 6 * * *", Layer.CODE),
    )


# -- a flow waiting for another package's data (R2.20; package-switch, design decision 5) ---------

STOCK = read_definitions(
    {
        "package": "stock-flows",
        "version": "2.0",
        "flows": [{"name": "stock-flows.stock-feed", "dataset": "stock-flows.stock"}],
        "datasets": [],
        "routes": [],
    }
)
WAITING = {
    "name": "shop-flows.orders-sync",
    "dataset": ORDERS,
    "ready": {"datasets": [{"dataset": "stock-flows.stock", "route": None}], "period": "day"},
}


def test_a_flow_waiting_for_an_off_flow_of_another_package_stays_off(
    clocked: Store, tenant: Context, database_url: str
):
    record(clocked, Caller(tenant, Role.OPERATOR), STOCK)
    record(clocked, Caller(tenant, Role.OPERATOR), shop(flows=[WAITING]))

    with pytest.raises(
        WaitsForAnOffFlowError,
        match="shop-flows.orders-sync waits for the data of stock-flows.stock-feed, which is off",
    ):
        set_setting(clocked, operator(tenant), "shop-flows.orders-sync", "on", "on", protected=False)

    assert [row[2] for row in audit(database_url, tenant, "refused")] == [
        "shop-flows.orders-sync waits for the data of stock-flows.stock-feed, which is off."
    ]


def test_a_flow_waiting_for_an_on_flow_of_another_package_is_switched_on(clocked: Store, tenant: Context):
    record(clocked, Caller(tenant, Role.OPERATOR), STOCK)
    record(clocked, Caller(tenant, Role.OPERATOR), shop(flows=[WAITING]))
    set_setting(clocked, operator(tenant), "stock-flows.stock-feed", "on", "on", protected=False)

    changed = set_setting(clocked, operator(tenant), "shop-flows.orders-sync", "on", "on", protected=False)

    assert changed.value == "on"


def test_switching_a_flow_off_is_never_refused_for_what_it_waits_for(clocked: Store, tenant: Context):
    record(clocked, Caller(tenant, Role.OPERATOR), STOCK)
    record(clocked, Caller(tenant, Role.OPERATOR), shop(flows=[WAITING]))

    assert set_setting(clocked, operator(tenant), "shop-flows.orders-sync", "on", "off", protected=False).value == "off"


# -- a full comparison's schedule (several-triggers, design decision 2) -------

COMPARISON = "full-comparison-schedule"
COMPARED = {
    "name": ORDERS,
    "change": {"kind": "cursor"},
    "compare": {"schedule": "0 2 * * *"},
    "settings": {COMPARISON: "0 2 * * *"},
}


def test_a_comparisons_schedule_is_set_on_a_dataset_that_declares_one(clocked: Store, tenant: Context):
    record(clocked, Caller(tenant, Role.OPERATOR), shop(datasets=[COMPARED]))

    assert set_setting(clocked, operator(tenant), ORDERS, COMPARISON, "0 3 * * *", protected=False).value == "0 3 * * *"


def test_a_comparisons_schedule_on_a_dataset_that_declares_none_is_refused_and_audited(
    clocked: Store, recorded: Context, database_url: str
):
    refused = f"the dataset {ORDERS} declares no full comparison: its code gives no compare=Compare(schedule=...)"
    with pytest.raises(DeclaresNoComparisonError, match=r"compare=Compare\(schedule=\.\.\.\)"):
        set_setting(clocked, operator(recorded), ORDERS, COMPARISON, "0 3 * * *", protected=False)

    assert audit(database_url, recorded, "refused") == [
        (f"{ORDERS}/{COMPARISON}", "system:test", f"{refused}.", None, None)
    ]


def test_a_comparisons_schedule_on_a_pushed_dataset_is_refused_naming_its_flows_schedule(
    clocked: Store, tenant: Context
):
    record(clocked, Caller(tenant, Role.OPERATOR), shop(datasets=[{"name": ORDERS, "change": {"kind": "events"}}]))

    with pytest.raises(DeclaresNoComparisonError) as refused:
        set_setting(clocked, operator(tenant), ORDERS, COMPARISON, "0 3 * * *", protected=False)

    assert str(refused.value) == (
        f"the dataset {ORDERS} declares no full comparison: a pushed dataset is compared on its flow's schedule"
    )


def test_a_comparisons_schedule_is_cleared_on_a_dataset_that_declares_none(clocked: Store, tenant: Context):
    record(clocked, Caller(tenant, Role.OPERATOR), shop(datasets=[COMPARED]))
    set_setting(clocked, operator(tenant), ORDERS, COMPARISON, "0 3 * * *", protected=False)
    record(clocked, Caller(tenant, Role.OPERATOR), shop("1.1"))

    assert clear_setting(clocked, operator(tenant), ORDERS, COMPARISON, protected=False).had_value


# -- a route's approval (approval-gate, design decision 5) -------------------

TILLS = "shop-flows.tills"
FREE = "approval-rule.no-free-items"
MOVES = "approval-rule.price-moves"
CLEARANCE = "approval-rule.clearance-items"


def tills(version: str = "1.0", *, free: str = "price < 1.00", **item: object) -> PackageDefinitions:
    """A route whose flow requires approval of free items and its mass-delete limits, and has two rules it does not."""
    settings = {MOVES: "price change > 30%", FREE: free, CLEARANCE: "flow code", "mass-delete-number": 50}
    required = {"rules": ["no-free-items"], "mass_delete": True}
    route = {"name": TILLS, "dataset": ORDERS, "settings": settings, "approval_required": required}
    return shop(version, routes=[route | item])


@pytest.fixture
def with_tills(clocked: Store, tenant: Context) -> Context:
    """A tenant where the package with the route `tills` has been recorded."""
    record(clocked, Caller(tenant, Role.OPERATOR), tills())
    return tenant


def set_tills(store: Store, context: Context, setting: str, value: str) -> str:
    return set_setting(store, operator(context), TILLS, setting, value, protected=False).value


def of_tills(store: Store, context: Context, setting: str) -> InForce:
    return in_force(store, context, setting, TILLS)


def test_a_routes_rules_are_shown_by_name_after_its_other_settings(clocked: Store, with_tills: Context):
    set_tills(clocked, with_tills, "approval-rule.any-new", "any new")

    shown = effective_settings(clocked, viewer(with_tills), TILLS).settings

    assert [(each.setting, each.value, each.layer) for each in shown[-4:]] == [
        ("approval-rule.any-new", "any new", Layer.OPERATOR),
        (CLEARANCE, "flow code", Layer.CODE),
        (FREE, "price < 1.00", Layer.CODE),
        (MOVES, "price change > 30%", Layer.CODE),
    ]


def test_an_operators_rule_that_was_cleared_is_shown_no_more(clocked: Store, with_tills: Context):
    set_tills(clocked, with_tills, "approval-rule.any-new", "any new")
    cleared = clear_setting(clocked, operator(with_tills), TILLS, "approval-rule.any-new", protected=False)

    shown = effective_settings(clocked, viewer(with_tills), TILLS).settings

    assert cleared.in_force == InForce("approval-rule.any-new", "off", Layer.DEFAULT)
    assert "approval-rule.any-new" not in [each.setting for each in shown]


def test_an_operators_value_is_shown_with_the_codes_under_it(clocked: Store, with_tills: Context):
    set_tills(clocked, with_tills, MOVES, "price change > 20%")

    shown = of_tills(clocked, with_tills, MOVES)

    assert (shown.value, shown.layer, shown.code) == ("price change > 20%", Layer.OPERATOR, "price change > 30%")


def test_clearing_a_rule_puts_the_flows_own_back(clocked: Store, with_tills: Context):
    set_tills(clocked, with_tills, MOVES, "off")
    clear_setting(clocked, operator(with_tills), TILLS, MOVES, protected=False)

    assert of_tills(clocked, with_tills, MOVES) == InForce(MOVES, "price change > 30%", Layer.CODE, read_version=2)


def test_what_the_flow_requires_is_shown_as_required(clocked: Store, with_tills: Context):
    shown = effective_settings(clocked, viewer(with_tills), TILLS).settings

    assert [each.setting for each in shown if each.is_required] == [
        "mass-delete-number",
        "mass-delete-share",
        "mass-delete-when",
        "mass-delete-least",
        FREE,
    ]


@pytest.mark.parametrize(
    ("setting", "value", "required"),
    [
        (FREE, "price < 0.50", "price < 1.00"),
        (FREE, "off", "price < 1.00"),
        (FREE, "any new", "price < 1.00"),
        ("mass-delete-number", "51", "a mass delete over 50 records or over 10%, counted from 10 deletes"),
        ("mass-delete-share", "none", "a mass delete over 50 records or over 10%, counted from 10 deletes"),
        ("mass-delete-when", "both", "a mass delete over 50 records or over 10%, counted from 10 deletes"),
        ("mass-delete-least", "11", "a mass delete over 50 records or over 10%, counted from 10 deletes"),
    ],
)
def test_loosening_what_the_flow_requires_is_refused_saying_what_it_requires(
    clocked: Store, with_tills: Context, setting: str, value: str, required: str
):
    with pytest.raises(LooserThanRequiredError) as refused:
        set_tills(clocked, with_tills, setting, value)

    assert (refused.value.setting, refused.value.value, refused.value.required) == (setting, value, required)
    assert of_tills(clocked, with_tills, setting).layer is not Layer.OPERATOR


@pytest.mark.parametrize(
    ("limits", "said"),
    [
        (
            {"mass-delete-number": "50", "mass-delete-share": "5%", "mass-delete-when": "both"},
            "a mass delete over 50 records and over 5%, counted from 10 deletes",
        ),
        ({"mass-delete-number": "none"}, "a mass delete over 10%, counted from 10 deletes"),
        ({"mass-delete-share": "none"}, "a mass delete over 100 records, counted from 10 deletes"),
    ],
    ids=["both", "share-only", "number-only"],
)
def test_the_required_limits_are_said_as_they_are(clocked: Store, tenant: Context, limits: dict[str, str], said: str):
    record(clocked, Caller(tenant, Role.OPERATOR), tills(settings={FREE: "price < 1.00", **limits}))

    with pytest.raises(LooserThanRequiredError) as refused:
        set_tills(clocked, tenant, "mass-delete-least", "500")

    assert refused.value.required == said


def test_a_refused_loosening_is_audited(clocked: Store, with_tills: Context, database_url: str):
    with pytest.raises(LooserThanRequiredError):
        set_tills(clocked, with_tills, FREE, "price < 0.50")

    [(row_key, _, reason, _, _)] = audit(database_url, with_tills, "refused")
    assert (row_key, reason) == (
        f"{TILLS}/{FREE}",
        f"the {FREE} cannot be 'price < 0.50': the flow requires at least 'price < 1.00'.",
    )


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        (FREE, "price < 1.00"),
        (FREE, "price < 2.00, hold delivery"),
        ("mass-delete-number", "20"),
        ("mass-delete-share", "5%"),
        ("mass-delete-least", "0"),
    ],
)
def test_what_is_as_strict_as_the_flow_requires_is_taken(clocked: Store, with_tills: Context, setting: str, value: str):
    assert set_tills(clocked, with_tills, setting, value) == value
    assert of_tills(clocked, with_tills, setting).layer is Layer.OPERATOR


def test_a_rule_that_is_not_required_can_be_switched_off(clocked: Store, with_tills: Context):
    assert set_tills(clocked, with_tills, MOVES, "off") == "off"


def test_a_new_version_that_requires_more_is_shown_in_force_over_the_operators(clocked: Store, with_tills: Context):
    set_tills(clocked, with_tills, FREE, "price < 2.00")
    record(clocked, Caller(with_tills, Role.OPERATOR), tills("1.1", free="price < 5.00"))

    assert of_tills(clocked, with_tills, FREE) == InForce(
        FREE, "price < 5.00", Layer.CODE, read_version=1, is_required=True, too_loose="price < 2.00"
    )


def stored_in_words(database_url: str, context: Context, setting: str, code: str, operators: str) -> None:
    """Puts back the rule's code and operator's values as an earlier version stored them, in words (ADR 0059)."""
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "UPDATE fcon.catalog_definition SET definition = jsonb_set(definition, ARRAY['settings', %s], to_jsonb(%s::text))"
            " WHERE tenant_id = %s AND definition ? 'settings' AND definition -> 'settings' ? %s",
            (setting, code, context.tenant_id, setting),
        )
        connection.execute(
            "UPDATE fcon.operator_setting SET value = %s WHERE tenant_id = %s AND setting = %s",
            (operators, context.tenant_id, setting),
        )


def test_a_rule_stored_in_the_earlier_words_is_shown_with_symbols(
    clocked: Store, with_tills: Context, database_url: str
):
    set_tills(clocked, with_tills, MOVES, "price change > 20%")
    stored_in_words(database_url, with_tills, MOVES, "price moves over 30%", "price moves over 20%")

    shown = of_tills(clocked, with_tills, MOVES)

    assert (shown.value, shown.code) == ("price change > 20%", "price change > 30%")


def test_an_operators_rule_stored_in_the_earlier_words_is_listed_with_symbols(
    clocked: Store, with_tills: Context, database_url: str
):
    set_tills(clocked, with_tills, MOVES, "price change > 20%")
    stored_in_words(database_url, with_tills, MOVES, "price moves over 30%", "price moves over 20%")

    [listed] = list_operator_values(clocked, viewer(with_tills))

    assert listed.value == "price change > 20%"


def test_an_operators_rule_stored_in_the_earlier_words_is_still_found_too_loose(
    clocked: Store, with_tills: Context, database_url: str
):
    set_tills(clocked, with_tills, FREE, "price < 2.00")
    record(clocked, Caller(with_tills, Role.OPERATOR), tills("1.1", free="price < 5.00"))
    stored_in_words(database_url, with_tills, FREE, "price below 5.00", "price below 2.00")

    assert of_tills(clocked, with_tills, FREE) == InForce(
        FREE, "price < 5.00", Layer.CODE, read_version=1, is_required=True, too_loose="price < 2.00"
    )


def test_one_limit_can_be_made_stricter_while_an_older_one_is_too_loose(clocked: Store, with_tills: Context):
    set_tills(clocked, with_tills, "mass-delete-number", "40")
    settings = {FREE: "price < 1.00", "mass-delete-number": 30}
    record(clocked, Caller(with_tills, Role.OPERATOR), tills("1.1", settings=settings))

    assert set_tills(clocked, with_tills, "mass-delete-share", "5%") == "5%"
    assert of_tills(clocked, with_tills, "mass-delete-number").value == "30"


def test_a_precondition_switched_off_can_be_switched_on_again(clocked: Store, with_tills: Context):
    set_tills(clocked, with_tills, CLEARANCE, "off")

    assert set_tills(clocked, with_tills, CLEARANCE, "flow code, hold group") == "flow code, hold group"


def test_a_change_to_a_precondition_a_new_version_no_longer_has_is_said_to_have_lapsed(
    clocked: Store, with_tills: Context
):
    set_tills(clocked, with_tills, CLEARANCE, "flow code, hold group")
    record(clocked, Caller(with_tills, Role.OPERATOR), tills("1.1", settings={FREE: "price < 1.00"}))

    assert of_tills(clocked, with_tills, CLEARANCE) == InForce(
        CLEARANCE, "off", Layer.DEFAULT, read_version=1, lapsed="flow code, hold group"
    )


@pytest.mark.parametrize("setting", [MOVES, "approval-rule.of-the-operator"])
def test_a_precondition_the_flow_does_not_have_is_refused(clocked: Store, with_tills: Context, setting: str):
    with pytest.raises(BadValueError) as refused:
        set_tills(clocked, with_tills, setting, "flow code")

    name = setting.removeprefix("approval-rule.")
    assert refused.value.expected == f"The flow has no precondition {name}: give another rule, or off."


@pytest.mark.parametrize(("write_mode", "whole"), [("upsert", False), ("replace_slice", True)])
def test_a_route_that_replaces_whole_slices_says_what_waits_waits_whole(
    clocked: Store, tenant: Context, write_mode: str, whole: bool
):
    record(clocked, Caller(tenant, Role.OPERATOR), tills(write_mode=write_mode))

    assert effective_settings(clocked, viewer(tenant), TILLS).waits_whole is whole
