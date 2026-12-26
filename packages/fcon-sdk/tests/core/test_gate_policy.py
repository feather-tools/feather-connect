"""A route's approval policy as it applies: the flow's settings with the operator's over them (approval-gate, decision 5).

Where the flow requires a rule or the mass-delete limits, the stricter of the two applies.
"""

from collections.abc import Mapping
from decimal import Decimal
from itertools import product

import pytest

from fcon_sdk.core.gate import MassDelete, limits_are_as_strict, read_rule
from fcon_sdk.core.gate_policy import (
    DEFAULTS,
    NamedRule,
    Policy,
    Required,
    limit_lines,
    policy_in_force,
    read_limits,
    read_share,
)

FREE = "approval-rule.no-free-items"
MOVES = "approval-rule.price-moves"
FREE_REQUIRED = Required(rules=frozenset({"no-free-items"}))


def rules(policy: Policy) -> dict[str, str]:
    return {name: str(each.rule) for name, each in policy.rules.items()}


def policy(
    flow: Mapping[str, str] | None = None, operator: Mapping[str, str] | None = None, required: Required | None = None
) -> Policy:
    return policy_in_force(flow or {}, operator or {}, required or Required())


def test_a_route_that_says_nothing_holds_a_mass_delete_only():
    assert policy() == Policy("exceptions", "slice", MassDelete(100, Decimal(10), "either", 10), False, {})


def test_the_product_defaults_are_spelled_as_settings():
    assert DEFAULTS == {
        "approval": "exceptions",
        "approval-group": "slice",
        "mass-delete-number": "100",
        "mass-delete-share": "10%",
        "mass-delete-when": "either",
        "mass-delete-least": "10",
    }


def test_the_operators_values_go_over_the_flows():
    now = policy({"approval": "watch", "approval-group": "department"}, {"approval": "by-group"})

    assert (now.mode, now.group) == ("by-group", "department")


@pytest.mark.parametrize(
    ("flow", "left"), [({}, {}), ({"approval-rule.clearance": "any new"}, {"clearance": "any new"})]
)
def test_an_operators_change_to_a_precondition_lapses_once_the_flow_has_none(
    flow: dict[str, str], left: dict[str, str]
):
    """The owner's decision of 23-Dec-2026: a delivery never stops for a precondition that is gone."""
    assert rules(policy(flow, {"approval-rule.clearance": "flow code, hold group"})) == left


def test_an_operators_change_to_a_precondition_the_flow_has_applies():
    flow, operator = {"approval-rule.clearance": "flow code"}, {"approval-rule.clearance": "flow code, hold group"}

    assert rules(policy(flow, operator)) == {"clearance": "flow code, hold group"}


def test_a_mode_of_an_earlier_version_is_the_mode_it_means():
    assert policy(operator={"approval": "always"}).mode == "every-delivery"


def test_an_operators_rule_goes_over_the_flows_of_its_name():
    now = policy({MOVES: "price moves over 30%"}, {MOVES: "price moves over 50%"})

    assert now.rules == {"price-moves": NamedRule(read_rule("price moves over 50%"), is_required=False)}


def test_an_operator_adds_a_rule_of_a_new_name():
    assert rules(policy({MOVES: "price moves over 30%"}, {"approval-rule.new": "any new"})) == {
        "new": "any new",
        "price-moves": "price moves over 30%",
    }


def test_the_rules_are_in_the_order_of_their_names():
    assert list(policy({MOVES: "price moves over 30%", FREE: "price below 1.00"}).rules) == [
        "no-free-items",
        "price-moves",
    ]


def test_a_rule_switched_off_is_not_in_the_policy():
    assert policy({MOVES: "price moves over 30%"}, {MOVES: "off"}).rules == {}


@pytest.mark.parametrize(
    ("operators", "applies"),
    [
        ("price below 2.00", "price below 2.00"),
        ("price below 0.50", "price below 1.00"),
        ("off", "price below 1.00"),
        ("price below 0.50, hold delivery", "price below 1.00, hold delivery"),
    ],
    ids=["stricter", "looser", "off", "looser-but-wider"],
)
def test_the_stricter_of_the_flows_and_the_operators_applies_for_a_required_rule(operators: str, applies: str):
    now = policy({FREE: "price below 1.00"}, {FREE: operators}, FREE_REQUIRED)

    assert (rules(now), now.rules["no-free-items"].is_required) == ({"no-free-items": applies}, True)


def test_a_required_rule_the_operator_left_alone_is_the_flows():
    assert rules(policy({FREE: "price below 1.00"}, {}, FREE_REQUIRED)) == {"no-free-items": "price below 1.00"}


def test_the_operators_limits_go_over_the_flows_one_by_one():
    now = policy({"mass-delete-number": "50", "mass-delete-least": "5"}, {"mass-delete-number": "200"})

    assert (now.limits, now.limits_required) == (MassDelete(200, Decimal(10), "either", 5), False)


def test_the_stricter_limits_apply_when_the_flow_requires_its_own():
    now = policy({"mass-delete-number": "50"}, {"mass-delete-number": "200"}, Required(mass_delete=True))

    assert (now.limits, now.limits_required) == (MassDelete(50, Decimal(10), "either", 10), True)


# Every kind of limits, over the values that matter.
LIMITS = [
    MassDelete(number, percent, when, least)
    for number, percent, when, least in product(
        (None, 5, 100), (None, Decimal(0), Decimal("12.5"), Decimal(100)), ("either", "both"), (0, 10, 200)
    )
]


def test_limits_read_back_from_their_settings_are_the_same():
    assert [read_limits(limit_lines(limits)) for limits in LIMITS] == LIMITS


def test_an_operator_never_undercuts_required_limits():
    undercut = [
        (flows, operators)
        for flows, operators in product(LIMITS, LIMITS)
        if not limits_are_as_strict(
            policy(limit_lines(flows), limit_lines(operators), Required(mass_delete=True)).limits, flows
        )
    ]

    assert undercut == []


@pytest.mark.parametrize(
    ("typed", "share"), [("10%", "10"), (" 2.50 % ", "2.5"), ("0%", "0"), ("100%", "100"), ("007%", "7")]
)
def test_a_share_is_a_percentage(typed: str, share: str):
    assert read_share(typed) == Decimal(share)


@pytest.mark.parametrize("typed", ["10", "101%", "100.1%", "-1%", "", "%", "ten%", "1e1%", "٣%", "0.10"])
def test_what_is_no_share_is_none(typed: str):
    assert read_share(typed) is None


# -- the fingerprint --------------------------------------------------------


def test_the_fingerprint_is_the_same_however_the_policy_came_about():
    flows = policy({"approval": "every-delivery", MOVES: "price moves over 30%", FREE: "any new"})
    operators = policy({FREE: "any new"}, {MOVES: "price moves over 30%", "approval": "always"})

    assert flows.fingerprint == operators.fingerprint


@pytest.mark.parametrize(
    ("operator", "required"),
    [
        ({"approval": "watch"}, Required()),
        ({"approval-group": "department"}, Required()),
        ({"mass-delete-share": "20%"}, Required()),
        ({MOVES: "price moves over 30%, hold group"}, Required()),
        ({FREE: "any new"}, Required()),
        ({}, Required(rules=frozenset({"price-moves"}))),
        ({}, Required(mass_delete=True)),
    ],
    ids=["mode", "group", "limit", "scope", "another-rule", "required-rule", "required-limits"],
)
def test_the_fingerprint_changes_with_the_policy(operator: dict[str, str], required: Required):
    flow = {MOVES: "price moves over 30%"}

    assert policy(flow, operator, required).fingerprint != policy(flow).fingerprint


# -- what the flow requires, in a definition --------------------------------


def test_what_the_flow_requires_is_read_back_from_its_definition():
    required = Required(rules=frozenset({"price-moves", "no-free-items"}), mass_delete=True)

    assert required.as_json() == {"rules": ["no-free-items", "price-moves"], "mass_delete": True}
    assert Required.from_json(required.as_json()) == required


def test_a_definition_that_says_nothing_requires_nothing():
    assert Required.from_json(None) == Required()
