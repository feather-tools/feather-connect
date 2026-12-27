"""What a switch would change, for its confirmation (packages-flows-workers-pages, design decision 3; `registry.switch_preview`).

The flows added, dropped, renamed and staying, each on or off after the switch; every switch-on
check the version fails, with where it is fixed; and nothing written, whatever is asked.
"""

from collections.abc import Callable

import psycopg
import pytest
from install_kit import a_version
from switch_kit import STOCK, WAITING, definitions_of, installed, operator, state_of, switch_on_flow, switched_on

from fcon_server.catalog.operator_settings import set_setting
from fcon_server.registry.switch_preview import FlowChange, SwitchPreview, preview_switch
from fcon_server.registry.switch_readiness import Problem
from fcon_server.registry.switching import switch
from fcon_server.store.context import Context
from fcon_server.store.errors import NotFoundError
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, NotAllowedError, Role

pytestmark = pytest.mark.database

ORDERS, RETURNS, STOCK_SYNC = "shop-flows.orders-sync", "shop-flows.returns-sync", "shop-flows.stock-sync"


def preview(store: Store, context: Context, version: str = "1.3") -> SwitchPreview:
    return preview_switch(store, operator(context), "shop-flows", version)


def test_the_flows_added_dropped_renamed_and_staying(store: Store, tenant: Context):
    installed(
        store,
        tenant,
        "1.2",
        definitions_of("1.2", flows=[{"name": ORDERS}, {"name": RETURNS}, {"name": "shop-flows.prices"}]),
    )
    switched_on(store, tenant, "1.2")
    set_setting(store, operator(tenant), ORDERS, "on", "on", protected=False)
    renamed = {"name": "shop-flows.price-sync", "renamed_from": "shop-flows.prices"}
    installed(store, tenant, "1.3", definitions_of("1.3", flows=[{"name": ORDERS}, {"name": STOCK_SYNC}, renamed]))

    shown = preview(store, tenant)

    assert shown.flows == (
        FlowChange(STOCK_SYNC, "added", is_on=False),
        FlowChange(RETURNS, "dropped", is_on=False),
        FlowChange("shop-flows.price-sync", "renamed", is_on=False, was="shop-flows.prices"),
        FlowChange(ORDERS, "stays", is_on=True),
    )
    assert (shown.live, shown.already, shown.problems) == ("1.2", None, ())


def test_every_flow_of_a_first_switch_is_added(store: Store, tenant: Context):
    installed(store, tenant, "1.3", definitions_of("1.3", flows=[{"name": ORDERS}]))

    shown = preview(store, tenant)

    assert (shown.flows, shown.live, shown.read_version) == ((FlowChange(ORDERS, "added", is_on=False),), None, 0)


def test_the_version_read_is_the_one_a_confirmation_sends(store: Store, tenant: Context):
    installed(store, tenant, "1.2")
    switched_on(store, tenant, "1.2")
    installed(store, tenant, "1.3")

    assert preview(store, tenant).read_version == state_of(store, tenant).row_version


def test_another_tenant_s_package_is_not_found(store: Store, tenant: Context, new_tenant: Callable[[], Context]):
    installed(store, tenant, "1.3")

    with pytest.raises(NotFoundError):
        preview(store, new_tenant())


def test_a_version_not_installed_names_the_problem(store: Store, tenant: Context):
    a_version(store, tenant, "1.3")

    assert preview(store, tenant).problems == (
        Problem("shop-flows 1.3 is not installed", "Install it first: fcon install shop-flows 1.3.", is_command=True),
    )


def test_a_flow_waiting_for_an_off_flow_is_fixed_on_that_flow(store: Store, tenant: Context):
    installed(store, tenant, "2.0", definitions_of("2.0", package="stock-flows", flows=STOCK), package="stock-flows")
    switched_on(store, tenant, "2.0", package="stock-flows")
    installed(store, tenant, "1.2", definitions_of("1.2", flows=WAITING))
    switched_on(store, tenant, "1.2")
    switch_on_flow(store, tenant, ORDERS)
    installed(store, tenant, "1.3", definitions_of("1.3", flows=WAITING))

    [problem] = preview(store, tenant).problems

    assert (problem.problem, problem.flow) == (
        "shop-flows.orders-sync waits for the data of stock-flows.stock-feed, which is off",
        "stock-flows.stock-feed",
    )


def test_a_flow_left_waiting_for_a_dropped_flow_is_fixed_on_itself(store: Store, tenant: Context):
    installed(store, tenant, "2.0", definitions_of("2.0", package="stock-flows", flows=STOCK), package="stock-flows")
    switched_on(store, tenant, "2.0", package="stock-flows")
    installed(store, tenant, "1.2", definitions_of("1.2", flows=WAITING))
    switched_on(store, tenant, "1.2")
    switch_on_flow(store, tenant, ORDERS)
    installed(store, tenant, "2.1", definitions_of("2.1", package="stock-flows", flows=[]), package="stock-flows")

    [problem] = preview_switch(store, operator(tenant), "stock-flows", "2.1").problems

    assert problem.flow == ORDERS


def test_a_version_on_or_on_its_way_has_nothing_to_confirm(store: Store, tenant: Context):
    installed(store, tenant, "1.2")
    switched_on(store, tenant, "1.2")
    installed(store, tenant, "1.3")
    switch(store, operator(tenant), "shop-flows", "1.3")

    assert (preview(store, tenant).already, preview(store, tenant, "1.2").already) == ("on its way", "on")


def test_a_switch_in_progress_it_would_replace_is_named(store: Store, tenant: Context):
    installed(store, tenant, "1.3")
    installed(store, tenant, "1.4")
    switch(store, operator(tenant), "shop-flows", "1.4")

    assert preview(store, tenant).replaces == "1.4"


def test_a_preview_writes_nothing(store: Store, tenant: Context, database_url: str):
    installed(store, tenant, "1.3")
    with psycopg.connect(database_url, autocommit=True) as connection:
        count = "SELECT count(*) FROM fcon.audit WHERE tenant_id = %s"
        before = connection.execute(count, [tenant.tenant_id]).fetchone()

        preview(store, tenant)

        assert connection.execute(count, [tenant.tenant_id]).fetchone() == before


@pytest.mark.parametrize("version", ["1.3", "9.9"], ids=["incomplete", "unknown"])
def test_a_version_not_published_is_not_found(store: Store, tenant: Context, version: str):
    a_version(store, tenant, "1.3", state="incomplete")

    with pytest.raises(NotFoundError):
        preview(store, tenant, version)


def test_a_viewer_may_not_ask(store: Store, tenant: Context):
    installed(store, tenant, "1.3")

    with pytest.raises(NotAllowedError):
        preview_switch(store, Caller(tenant, Role.VIEWER), "shop-flows", "1.3")


def pushed_orders(*, fetches: bool) -> dict[str, object]:
    """The orders the shop pushes as events, their source able to fetch one by its key or not."""
    implements = ["read", "fetch"] if fetches else ["read"]
    return {"name": "shop-flows.orders", "change": {"kind": "events"}, "source": {"implements": implements}}


def test_a_version_taking_fetch_away_from_pushed_orders_says_to_keep_it_or_use_a_new_dataset(
    store: Store, tenant: Context
):
    installed(store, tenant, "1.2", definitions_of("1.2", datasets=[pushed_orders(fetches=True)]))
    switched_on(store, tenant, "1.2")
    installed(store, tenant, "1.3", definitions_of("1.3", datasets=[pushed_orders(fetches=False)]))

    assert preview(store, tenant).problems == (
        Problem(
            "the source of shop-flows.orders can't fetch a record by its key, as its last version could",
            "Keep `fetch` in the source, or put that data in a new dataset.",
        ),
    )


def test_going_back_to_a_version_without_fetch_says_to_switch_the_flow_off(store: Store, tenant: Context):
    installed(store, tenant, "1.2", definitions_of("1.2", datasets=[pushed_orders(fetches=False)]))
    switched_on(store, tenant, "1.2")
    installed(store, tenant, "1.3", definitions_of("1.3", datasets=[pushed_orders(fetches=True)]))
    switched_on(store, tenant, "1.3")

    assert preview(store, tenant, "1.2").problems == (
        Problem(
            "the source of shop-flows.orders can't fetch a record by its key, as its last version could",
            "To go back, switch the flow off and publish a fix that keeps `fetch`.",
        ),
    )


def test_a_version_keeping_fetch_for_pushed_orders_has_no_problem(store: Store, tenant: Context):
    installed(store, tenant, "1.2", definitions_of("1.2", datasets=[pushed_orders(fetches=True)]))
    switched_on(store, tenant, "1.2")
    installed(store, tenant, "1.3", definitions_of("1.3", datasets=[pushed_orders(fetches=True)]))

    assert preview(store, tenant).problems == ()
