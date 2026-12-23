"""A route as the ledger reads it: its approval policy as it applies now (approval-gate, design decisions 4 and 5)."""

from collections.abc import Callable, Mapping
from decimal import Decimal
from uuid import UUID

import pytest

from fcon_sdk.core.gate import MassDelete
from fcon_server.delivery.routes import Route, route
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

type NewCatalog = Callable[[Context, Mapping[str, Mapping[str, object]]], tuple[UUID, dict[str, UUID]]]
type SetSetting = Callable[[Context, UUID, str, str], None]
type Tills = Callable[..., Route]

FREE = "approval-rule.no-free-items"


@pytest.fixture
def tills(store: Store, tenant: Context, new_catalog: NewCatalog, set_setting: SetSetting) -> Tills:
    """A maker of the route `tills`: its definition's own items, and the operator's values of its settings."""

    def make(operator: Mapping[str, str] | None = None, **items: object) -> Route:
        route_id = new_catalog(tenant, {"tills": items})[1]["tills"]
        for setting, value in (operator or {}).items():
            set_setting(tenant, route_id, setting, value)
        with store.transaction(tenant) as tx:
            return route(tx, route_id)

    return make


def test_a_route_nobody_said_anything_about_holds_a_mass_delete_only(tills: Tills):
    policy = tills().policy

    assert (policy.mode, policy.group, policy.limits, policy.rules) == (
        "exceptions",
        "slice",
        MassDelete(100, Decimal(10), "either", 10),
        {},
    )


def test_the_operators_values_go_over_the_flows_in_the_policy(tills: Tills):
    policy = tills(
        {"approval": "watch", FREE: "price below 0.50"}, settings={"approval": "never", FREE: "price below 1.00"}
    ).policy

    assert (policy.mode, str(policy.rules["no-free-items"].rule)) == ("watch", "price below 0.50")


def test_the_stricter_applies_where_the_flow_requires_its_own(tills: Tills):
    policy = tills(
        {FREE: "price below 0.50", "mass-delete-number": "500"},
        settings={FREE: "price below 1.00"},
        approval_required={"rules": ["no-free-items"], "mass_delete": True},
    ).policy

    assert (str(policy.rules["no-free-items"].rule), policy.limits.number) == ("price below 1.00", 100)
    assert (policy.rules["no-free-items"].is_required, policy.limits_required) == (True, True)


@pytest.mark.parametrize(
    ("mode", "acts_as"),
    [
        ("every-record", "every-delivery"),
        ("by-group", "every-delivery"),
        ("exceptions", "exceptions"),
        ("watch", "watch"),
        ("never", "never"),
    ],
)
def test_a_route_that_replaces_whole_slices_waits_whole(tills: Tills, mode: str, acts_as: str):
    assert tills({"approval": mode}, write_mode="replace_slice").policy.mode == acts_as


def test_two_routes_of_one_policy_have_one_fingerprint(tills: Tills):
    flows = tills(settings={"approval": "every-delivery"})
    operators = tills({"approval": "always"})

    assert flows.policy.fingerprint == operators.policy.fingerprint != tills().policy.fingerprint


@pytest.mark.parametrize(
    ("mode", "holds"),
    [
        ("every-delivery", True),
        ("always", True),
        ("every-record", True),  # the whole delivery until the worker holds each record
        ("per-record", True),
        ("exceptions", False),
        ("by-group", False),
        ("watch", False),
        ("never", False),
    ],
)
def test_a_delivery_is_held_as_it_is_made_in_these_modes_only(tills: Tills, mode: str, holds: bool):
    assert tills({"approval": mode}).needs_approval is holds


def test_a_setting_is_the_operators_else_the_flows_else_the_products(tills: Tills):
    route = tills({"tries": "2"}, settings={"tries": "3", "batch-size": "10"})

    assert (route.setting("tries"), route.setting("batch-size"), route.setting("time-limit")) == ("2", "10", "1h")
