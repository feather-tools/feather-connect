"""A budget's limits, as an operator sets, clears and lists them (call-budgets design decisions 2 and 3).

Limits are optional, one per window, with a reserved share for high priority. Setting changes only
the values given; clearing sets every limit back to none. Each change is audited with its reason,
needs one in a protected environment, and wakes the budget's waiters at once. The list holds every
budget the code names or an operator set, with each window's calls used now. Each test has a
tenant of its own.
"""

import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from server_kit import a_delivery

from fcon_server.api.environment import Environment, NeedsAReasonError
from fcon_server.budgets.blocks import Granted, take
from fcon_server.budgets.limits import (
    LimitsRefusedError,
    ListedBudget,
    NewLimits,
    WindowUse,
    clear_limits,
    list_budgets,
    set_limits,
)
from fcon_server.budgets.waits import park
from fcon_server.catalog.definitions import read_definitions
from fcon_server.catalog.recording import record
from fcon_server.engine.claims import claim
from fcon_server.engine.settings import default_settings
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, NotAllowedError, Role

pytestmark = pytest.mark.database

OPEN = Environment("test")
PROTECTED = Environment("production", protected=True)
LATER = datetime(2099, 1, 1, tzinfo=UTC)


def operator(context: Context, reason: str | None = None) -> Caller:
    return Caller(replace(context, reason=reason), Role.OPERATOR)


def viewer(context: Context) -> Caller:
    return Caller(context, Role.VIEWER)


def listed(store: Store, context: Context, name: str = "shop-api") -> ListedBudget:
    return next(each for each in list_budgets(store, viewer(context)) if each.name == name)


def audit(database_url: str, context: Context, action: str) -> list[tuple[Any, ...]]:
    with psycopg.connect(database_url) as connection:
        return connection.execute(
            "SELECT row_key, reason, after->>'per_day' FROM fcon.audit"
            " WHERE tenant_id = %s AND table_name = 'fcon.budget' AND action = %s ORDER BY created_at, id",
            (context.tenant_id, action),
        ).fetchall()


# -- setting ----------------------------------------------------------------------


def test_a_limit_set_is_listed(store: Store, tenant: Context):
    set_limits(store, operator(tenant), OPEN, "shop-api", NewLimits(per_day=100))

    shown = listed(store, tenant)
    assert (shown.per_second, shown.per_minute, shown.per_hour, shown.per_day) == (None, None, None, 100)


def test_a_set_gives_the_budget_as_it_is_now(store: Store, tenant: Context):
    shown = set_limits(store, operator(tenant), OPEN, "shop-api", NewLimits(per_second=5, reserved_percent=30))

    assert (shown.name, shown.per_second, shown.reserved_percent) == ("shop-api", 5, 30)


def test_a_set_keeps_the_limits_it_was_not_given(store: Store, tenant: Context):
    set_limits(store, operator(tenant), OPEN, "shop-api", NewLimits(per_day=100, reserved_percent=20))

    set_limits(store, operator(tenant), OPEN, "shop-api", NewLimits(per_second=5))

    shown = listed(store, tenant)
    assert (shown.per_second, shown.per_day, shown.reserved_percent) == (5, 100, 20)


def test_a_set_is_audited_with_its_reason(store: Store, tenant: Context, database_url: str):
    set_limits(store, operator(tenant, "the shop allows 100 a day"), OPEN, "shop-api", NewLimits(per_day=100))
    set_limits(store, operator(tenant, "raised by the shop"), OPEN, "shop-api", NewLimits(per_day=200))

    inserted, updated = audit(database_url, tenant, "insert"), audit(database_url, tenant, "update")
    assert ([row[1:] for row in inserted], [row[1:] for row in updated]) == (
        [("the shop allows 100 a day", "100")],
        [("raised by the shop", "200")],
    )


def test_a_set_to_the_limits_there_already_writes_nothing(store: Store, tenant: Context, database_url: str):
    set_limits(store, operator(tenant), OPEN, "shop-api", NewLimits(per_day=100))

    set_limits(store, operator(tenant), OPEN, "shop-api", NewLimits(per_day=100))

    assert audit(database_url, tenant, "update") == []


def test_a_protected_environment_refuses_a_set_without_a_reason(store: Store, tenant: Context):
    with pytest.raises(NeedsAReasonError):
        set_limits(store, operator(tenant), PROTECTED, "shop-api", NewLimits(per_day=100))

    assert list_budgets(store, viewer(tenant)) == []


def test_a_protected_environments_refusal_is_audited(store: Store, tenant: Context, database_url: str):
    with pytest.raises(NeedsAReasonError):
        set_limits(store, operator(tenant), PROTECTED, "shop-api", NewLimits(per_day=100))

    assert audit(database_url, tenant, "refused") == [("shop-api", "production needs a reason for every change.", None)]


def test_a_protected_environment_takes_a_set_with_a_reason(store: Store, tenant: Context):
    set_limits(store, operator(tenant, "the shop's limit"), PROTECTED, "shop-api", NewLimits(per_day=100))

    assert listed(store, tenant).per_day == 100


@pytest.mark.parametrize(
    ("name", "limits", "refused"),
    [
        ("Shop API", NewLimits(per_day=100), "'Shop API' is not a budget's name"),
        ("shop-api", NewLimits(per_day=0), "a limit is a whole number of calls from 1 up: per_day 0"),
        ("shop-api", NewLimits(per_minute=-5), "a limit is a whole number of calls from 1 up: per_minute -5"),
        ("shop-api", NewLimits(per_hour=2_000_000_000), "a limit is at most 1000000000 calls: per_hour 2000000000"),
        ("shop-api", NewLimits(reserved_percent=91), "the reserved share is a whole percent from 0 to 90: 91"),
        ("shop-api", NewLimits(), "no limit to set: give at least one"),
        (
            "shop-api",
            NewLimits(per_second=1, reserved_percent=10),
            "1 a second with 10% reserved leaves no calls for normal-priority work",
        ),
    ],
    ids=["name", "zero", "below-zero", "too-many", "reserve", "nothing", "nothing-for-normal"],
)
def test_a_wrong_set_is_refused_and_audited(  # the fixtures, and one refusal's three facts
    store: Store, tenant: Context, database_url: str, name: str, limits: NewLimits, refused: str
):
    with pytest.raises(LimitsRefusedError, match=refused):
        set_limits(store, operator(tenant), OPEN, name, limits)

    assert audit(database_url, tenant, "refused") == [(name, f"{refused}.", None)]


def test_a_reserve_added_to_limits_there_already_that_leaves_nothing_for_normal_priority_is_refused(
    store: Store, tenant: Context, database_url: str
):
    set_limits(store, operator(tenant), OPEN, "shop-api", NewLimits(per_minute=5))

    with pytest.raises(LimitsRefusedError, match="5 a minute with 90% reserved leaves no calls"):
        set_limits(store, operator(tenant), OPEN, "shop-api", NewLimits(reserved_percent=90))

    assert (listed(store, tenant).reserved_percent, len(audit(database_url, tenant, "refused"))) == (0, 1)


def test_a_viewer_may_not_set_limits(store: Store, tenant: Context):
    with pytest.raises(NotAllowedError):
        set_limits(store, viewer(tenant), OPEN, "shop-api", NewLimits(per_day=100))


# -- clearing ---------------------------------------------------------------------


def test_a_clear_limits_nothing(store: Store, tenant: Context):
    set_limits(store, operator(tenant), OPEN, "shop-api", NewLimits(per_second=5, per_day=100, reserved_percent=30))

    shown = clear_limits(store, operator(tenant), OPEN, "shop-api")

    assert (shown.per_second, shown.per_day, shown.reserved_percent) == (None, None, 0)


def test_a_clear_is_audited_with_its_reason(store: Store, tenant: Context, database_url: str):
    set_limits(store, operator(tenant), OPEN, "shop-api", NewLimits(per_day=100))

    clear_limits(store, operator(tenant, "the shop lifted its limit"), OPEN, "shop-api")

    assert [row[1:] for row in audit(database_url, tenant, "update")] == [("the shop lifted its limit", None)]


def test_a_clear_of_a_budget_never_set_writes_nothing(store: Store, tenant: Context, database_url: str):
    shown = clear_limits(store, operator(tenant), OPEN, "shop-api")

    assert (shown.per_day, audit(database_url, tenant, "insert")) == (None, [])


def test_a_protected_environment_refuses_a_clear_without_a_reason(store: Store, tenant: Context):
    set_limits(store, operator(tenant), OPEN, "shop-api", NewLimits(per_day=100))

    with pytest.raises(NeedsAReasonError):
        clear_limits(store, operator(tenant), PROTECTED, "shop-api")

    assert listed(store, tenant).per_day == 100


def test_a_viewer_may_not_clear_limits(store: Store, tenant: Context):
    with pytest.raises(NotAllowedError):
        clear_limits(store, viewer(tenant), OPEN, "shop-api")


# -- waking ------------------------------------------------------------------------


def waiting_task(store: Store, tenant: Context, flow_id: UUID) -> UUID:
    """A deliver task of the flow, claimed, then parked waiting for shop-api."""
    with store.transaction(tenant) as tx:
        add_task(tx, NewTask(kind="deliver", flow_id=flow_id, package_version="1.0.0", delivery_id=a_delivery(tx)))
    with store.transaction(tenant) as tx:
        claimed = claim(tx, default_settings())
    assert claimed is not None
    with store.transaction(tenant) as tx:
        park(tx, claimed, "shop-api", LATER)
    return claimed.id


def state(database_url: str, task_id: UUID) -> str:
    with psycopg.connect(database_url) as connection:
        row = connection.execute("SELECT state FROM fcon.task WHERE id = %s", [task_id]).fetchone()
    assert row is not None
    return str(row[0])


@pytest.mark.usefixtures("empty_queue")
def test_a_set_wakes_the_budgets_waiters(store: Store, tenant: Context, flow_id: UUID, database_url: str):
    task_id = waiting_task(store, tenant, flow_id)

    set_limits(store, operator(tenant), OPEN, "shop-api", NewLimits(per_day=200))

    assert state(database_url, task_id) == "queued"


@pytest.mark.usefixtures("empty_queue")
def test_a_clear_wakes_the_budgets_waiters(store: Store, tenant: Context, flow_id: UUID, database_url: str):
    set_limits(store, operator(tenant), OPEN, "shop-api", NewLimits(per_day=100))
    task_id = waiting_task(store, tenant, flow_id)

    clear_limits(store, operator(tenant), OPEN, "shop-api")

    assert state(database_url, task_id) == "queued"


# -- logs -------------------------------------------------------------------------


def test_a_limit_change_is_logged(store: Store, tenant: Context, caplog: pytest.LogCaptureFixture):
    with caplog.at_level(logging.INFO, logger="fcon.budgets"):
        set_limits(store, operator(tenant), OPEN, "shop-api", NewLimits(per_day=100))
        clear_limits(store, operator(tenant), OPEN, "shop-api")

    assert f"tenant {tenant.tenant_id}: budget shop-api: limits set: 100 a day, 0% reserved" in caplog.text
    assert f"tenant {tenant.tenant_id}: budget shop-api: limits cleared" in caplog.text


# -- listing ----------------------------------------------------------------------


def test_the_list_holds_the_budgets_the_code_names(store: Store, tenant: Context):
    definitions = {
        "package": "shop-flows",
        "version": "1.0",
        "flows": [{"name": "shop-flows.daily"}],
        "datasets": [{"name": "shop-flows.orders", "key": ["order_id"], "budget": "shop-api"}],
        "routes": [{"name": "shop-flows.stock", "dataset": "shop-flows.orders", "budget": "stock-api"}],
    }
    record(store, Caller(tenant, Role.DEVELOPER), read_definitions(definitions))

    shown = list_budgets(store, viewer(tenant))

    assert [(each.name, each.is_named_in_code, each.per_day) for each in shown] == [
        ("shop-api", True, None),
        ("stock-api", True, None),
    ]


def test_the_list_holds_the_budgets_an_operator_set_by_name(store: Store, tenant: Context):
    for name in ("stock-api", "mail-api"):
        set_limits(store, operator(tenant), OPEN, name, NewLimits(per_hour=10))

    assert [(each.name, each.is_named_in_code) for each in list_budgets(store, viewer(tenant))] == [
        ("mail-api", False),
        ("stock-api", False),
    ]


def test_the_list_shows_the_calls_used_today(store: Store, tenant: Context):
    answer = take(store, tenant.tenant_id, "shop-api", "normal", want=7, cost=1)
    assert isinstance(answer, Granted)

    shown = listed(store, tenant)

    assert [(each.length, each.used) for each in shown.windows] == [("day", 7)]


def test_the_list_gives_each_windows_start(store: Store, tenant: Context):
    answer = take(store, tenant.tenant_id, "shop-api", "normal", want=7, cost=1)
    assert isinstance(answer, Granted)

    (day,) = listed(store, tenant).windows

    assert day == WindowUse("day", 7, dict(answer.block.windows)["day"])


def test_the_list_counts_a_window_that_has_passed_as_unused(store: Store, tenant: Context, database_url: str):
    answer = take(store, tenant.tenant_id, "shop-api", "normal", want=7, cost=1)
    assert isinstance(answer, Granted)
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "UPDATE fcon.budget_window SET window_start = window_start - interval '2 days' WHERE tenant_id = %s",
            [tenant.tenant_id],
        )

    (day,) = listed(store, tenant).windows

    assert (day.used, day.window_start > datetime.now(UTC) - timedelta(days=1)) == (0, True)


def test_the_list_holds_a_budget_counted_today_that_nothing_names_now(store: Store, tenant: Context):
    take(store, tenant.tenant_id, "old-api", "normal", want=3, cost=1)

    assert [(each.name, each.is_named_in_code) for each in list_budgets(store, viewer(tenant))] == [("old-api", False)]


def test_the_list_leaves_out_another_tenants_budgets(store: Store, tenant: Context, new_tenant: Callable[[], Context]):
    other = new_tenant()
    set_limits(store, operator(other), OPEN, "shop-api", NewLimits(per_day=100))

    assert list_budgets(store, viewer(tenant)) == []
