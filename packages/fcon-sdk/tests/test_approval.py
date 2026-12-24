"""A route's approval in the flow's code: `Route(approval=...)` and `@route.needs_approval` (approval-gate, decision 5)."""

from typing import Any

import pytest

import fcon_sdk as fc
from fcon_sdk.core.gate_policy import Required, policy_in_force


def refused(code: str, make: Any, *args: Any, **kwargs: Any) -> fc.FlowCodeError:
    with pytest.raises(fc.FlowCodeError) as caught:
        make(*args, **kwargs)
    assert caught.value.code == code, caught.value
    return caught.value


def clearance_items(change: fc.Change) -> object:
    """A precondition: every clearance item waits."""
    return (change.record or {})["category"] == "clearance"


def test_a_route_that_says_nothing_about_approval_gives_no_settings(crm: fc.Destination):
    route = fc.Route(crm)

    assert (route.approval_settings, route.approval_required) == ({}, Required())


@pytest.mark.parametrize(
    ("given", "mode"),
    [
        ("every-record", "every-record"),
        ("watch", "watch"),
        ("never", "never"),
        ("always", "every-delivery"),
        ("per-record", "every-record"),
    ],
)
def test_a_mode_alone_may_be_given_as_a_text(crm: fc.Destination, given: Any, mode: str):
    assert fc.Route(crm, approval=given).approval_settings == {"approval": mode}


def test_the_designer_sets_the_mode_with_its_group(crm: fc.Destination):
    route = fc.Route(crm, approval=fc.Approval(mode="by-group", group="department"))

    assert route.approval_settings == {"approval": "by-group", "approval-group": "department"}


def test_the_designer_sets_what_a_mass_delete_is(crm: fc.Destination):
    limits = fc.MassDelete(number=50, share="12.50%", when="both", least=5)

    assert fc.Route(crm, approval=fc.Approval(mass_delete=limits)).approval_settings == {
        "mass-delete-number": "50",
        "mass-delete-share": "12.5%",
        "mass-delete-when": "both",
        "mass-delete-least": "5",
    }


def test_a_limit_given_as_none_is_not_set(crm: fc.Destination):
    settings = fc.Route(crm, approval=fc.Approval(mass_delete=fc.MassDelete(share=None))).approval_settings

    assert (settings["mass-delete-number"], settings["mass-delete-share"]) == ("100", "none")


def test_each_rule_is_a_line_under_its_name(crm: fc.Destination):
    rules = {"price-moves": " price  moves over 30 %", "deletes": fc.Rule("any delete, hold group")}

    assert fc.Route(crm, approval=fc.Approval(rules=rules)).approval_settings == {
        "approval-rule.price-moves": "price moves over 30%",
        "approval-rule.deletes": "any delete, hold group",
    }


def test_the_designer_marks_what_is_required(crm: fc.Destination):
    approval = fc.Approval(
        mass_delete=fc.MassDelete(required=True),
        rules={"price-moves": "price moves over 30%", "no-free-items": fc.Rule("price below 1.00", required=True)},
    )

    assert fc.Route(crm, approval=approval).approval_required == Required(frozenset({"no-free-items"}), True)


def test_a_precondition_is_a_rule_named_after_its_function(crm: fc.Destination):
    route = fc.Route(crm)

    assert route.needs_approval(clearance_items) is clearance_items
    assert route.approval_settings == {"approval-rule.clearance-items": "flow code"}
    assert route.preconditions["clearance-items"].function is clearance_items
    assert route.approval_required == Required()


def test_a_precondition_may_be_required_with_more_held_around_it(crm: fc.Destination):
    route = fc.Route(crm, approval=fc.Approval(rules={"new": fc.Rule("any new", required=True)}))

    @route.needs_approval(hold="delivery", required=True)
    def clearance(change: fc.Change) -> bool:
        return change.op == "upsert"

    assert route.preconditions["clearance"].function is clearance
    assert route.approval_settings["approval-rule.clearance"] == "flow code, hold delivery"
    assert route.approval_required == Required(rules=frozenset({"new", "clearance"}))


def test_the_policy_reads_back_what_the_designer_wrote(crm: fc.Destination):
    route = fc.Route(crm, approval=fc.Approval(mode="watch", rules={"new": fc.Rule("any new", required=True)}))
    route.needs_approval(clearance_items)

    policy = policy_in_force(route.approval_settings, {}, route.approval_required)

    assert (policy.mode, {name: (str(each.rule), each.is_required) for name, each in policy.rules.items()}) == (
        "watch",
        {"clearance-items": ("flow code", False), "new": ("any new", True)},
    )


# -- over a table of slices ----------------------------------------------------------------------


@pytest.fixture
def fanned(crm: fc.Destination) -> fc.Route:
    """A route over two stores, every record of which waits."""
    rows = [fc.Slice("store-01", destination=crm), fc.Slice("store-02", destination=crm)]
    return fc.Route(fc.Slices("store", rows), name="tills", approval="every-record")


def test_every_rows_route_has_the_tables_approval(fanned: fc.Route):
    rows = fanned.fanned_out()
    fanned.needs_approval(clearance_items)

    expected = {"approval": "every-record", "approval-rule.clearance-items": "flow code"}
    assert [each.approval_settings for each in rows] == [expected, expected]


def test_a_precondition_on_one_rows_route_is_refused(fanned: fc.Route):
    refused("transform-on-fanned-route", fanned.fanned_out()[0].needs_approval, clearance_items)


# -- mistakes ------------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["sometimes", "", 3])
def test_a_mode_that_is_none_is_refused(crm: fc.Destination, mode: Any):
    error = refused("bad-approval-mode", fc.Route, crm, approval=mode)

    assert "one of exceptions, every-record" in error.fix


def test_a_line_that_is_no_rule_is_refused_saying_what_one_is():
    error = refused("bad-rule", fc.Approval, rules={"price-moves": "price jumps over 30%"})

    assert (error.where, error.message) == ("rule price-moves", "'price jumps over 30%' is not a rule")
    assert "'price moves over 30%'" in error.fix


@pytest.mark.parametrize(
    "line", ["p" * 300 + " changes", "p" * 279 + " changes,hold delivery"], ids=["typed", "spelled"]
)
def test_a_rule_too_long_is_refused_saying_how_long_one_can_be(line: str):
    error = refused("bad-rule", fc.Approval, rules={"price-moves": line})

    assert error.fix == "A rule is at most 300 characters."


@pytest.mark.parametrize("line", [30, None])
def test_a_rule_that_is_no_text_is_refused(line: Any):
    refused("bad-rule", fc.Approval, rules={"price-moves": line})


@pytest.mark.parametrize("name", ["Price", "no_free_items", "1st", "", "a" * 65, 7])
def test_a_rule_name_no_setting_can_have_is_refused(name: Any):
    error = refused("bad-rule-name", fc.Approval, rules={name: "any new"})

    assert "a-z, 0-9 and -" in error.fix


def test_a_precondition_whose_function_can_name_no_rule_is_refused(crm: fc.Destination):
    def Clearance(change: fc.Change) -> bool:
        return change.op == "upsert"

    refused("bad-rule-name", fc.Route(crm).needs_approval, Clearance)


@pytest.mark.parametrize("line", ["flow code", "flow code, hold group"])
def test_flow_code_written_as_a_rule_is_refused_saying_how_to_attach_it(line: str):
    error = refused("bad-rule", fc.Approval, rules={"clearance": line})

    assert "@route.needs_approval" in error.fix


def test_a_precondition_of_a_rules_name_is_refused(crm: fc.Destination):
    route = fc.Route(crm, approval=fc.Approval(rules={"clearance-items": "any new"}))

    refused("rule-named-twice", route.needs_approval, clearance_items)


def test_two_preconditions_of_one_name_are_refused(crm: fc.Destination):
    route = fc.Route(crm)
    route.needs_approval(clearance_items)

    refused("rule-named-twice", route.needs_approval, clearance_items)


def test_a_precondition_that_holds_something_else_is_refused(crm: fc.Destination):
    refused("bad-hold", fc.Route(crm).needs_approval(hold="store"), clearance_items)  # pyright: ignore[reportArgumentType, reportCallIssue]


@pytest.mark.parametrize(
    ("limits", "said"),
    [
        ({"number": -1}, "number"),
        ({"number": 1.5}, "number"),
        ({"number": 10**9}, "number"),
        ({"share": 0.1}, "share"),
        ({"share": "10"}, "share"),
        ({"share": "110%"}, "share"),
        ({"when": "all"}, "when"),
        ({"least": -1}, "least"),
        ({"least": None}, "least"),
    ],
)
def test_a_limit_that_is_none_is_refused_naming_it(limits: Any, said: str):
    error = refused("bad-mass-delete", fc.MassDelete, **limits)

    assert error.message.startswith(f"{said} is ")


@pytest.mark.parametrize("group", ["", " ", "a\nb", "d" * 101, 3])
def test_a_group_that_names_no_field_is_refused(group: Any):
    refused("bad-approval-group", fc.Approval, group=group)
