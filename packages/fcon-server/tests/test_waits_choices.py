"""The boxes of the What waits page: ticked from the rules in force, and saved as the fewest setting changes (approval-ticks, decision 2).

Pure: the settings in force are made here, as the settings service gives them.
"""

from fcon_server.catalog.operator_settings import InForce, Layer
from fcon_server.delivery.trying import LastWeek, WouldHold
from fcon_server.waits_box_views import needs_approval
from fcon_server.waits_choices import Box, boxes, changes_of

RULE = "approval-rule."


def flows(name: str, line: str, *, required: bool = False) -> InForce:
    """The flow's rule, no operator's value over it."""
    return InForce(RULE + name, line, Layer.CODE, is_required=required)


def operators(name: str, line: str, flows_line: str | None = None) -> InForce:
    """The operator's rule, over the flow's line, or over nothing."""
    below = InForce(RULE + name, "off", Layer.DEFAULT) if flows_line is None else flows(name, flows_line)
    return InForce(RULE + name, line, Layer.OPERATOR, changed_by="user:olive", below=below, read_version=1)


def box(settings: list[InForce], key: str) -> Box:
    return next(each for each in boxes(settings) if each.key == key)


# -- what each box shows -----------------------------------------------------------------------


def test_a_route_without_rules_has_the_three_boxes_unticked():
    shown = boxes([InForce("approval", "exceptions", Layer.DEFAULT)])

    assert [(each.key, each.label, each.ticked, each.scope) for each in shown] == [
        ("any-delete", "Every delete", False, "change"),
        ("any-new", "Every new record", False, "change"),
        ("any-update", "Every update", False, "change"),
    ]


def test_a_box_is_ticked_by_a_rule_of_its_kind_whatever_its_name():
    settings = [flows("deletes", "any delete, hold group"), operators("gone", "any delete")]

    ticked = box(settings, "any-delete")

    assert (ticked.ticked, ticked.scope, [each.setting for each in ticked.holding]) == (
        True,
        "group",
        [RULE + "deletes", RULE + "gone"],
    )


def test_a_rule_switched_off_leaves_its_box_unticked():
    assert box([operators("deletes", "off", "any delete")], "any-delete").ticked is False


def test_each_flow_code_rule_has_a_box_of_its_own_name():
    settings = [flows("is-odd", "flow code"), operators("clearance", "off", "flow code"), flows("dear", "amount > 9")]

    shown = [(each.key, each.label, each.ticked) for each in boxes(settings)[3:]]

    assert shown == [("code.is-odd", "is-odd", True), ("code.clearance", "clearance", False)]


def test_a_box_a_rule_the_flow_requires_holds_is_required():
    assert box([flows("deletes", "any delete", required=True)], "any-delete").is_required is True
    assert box([flows("deletes", "any delete")], "any-delete").is_required is False


# -- what saving it changes --------------------------------------------------------------------


def test_ticking_a_box_sets_the_rule_named_after_it():
    assert changes_of(boxes([]), {"any-delete": "change"}, only_required=False) == [(RULE + "any-delete", "any delete")]


def test_ticking_a_box_with_more_waiting_says_so_in_its_line():
    assert changes_of(boxes([]), {"any-new": "delivery"}, only_required=False) == [
        (RULE + "any-new", "any new, hold delivery")
    ]


def test_ticking_a_box_turns_back_on_the_flows_rule_switched_off():
    settings = [operators("deletes", "off", "any delete")]

    assert changes_of(boxes(settings), {"any-delete": "change"}, only_required=False) == [(RULE + "deletes", None)]


def test_ticking_a_box_with_another_scope_than_the_flows_sets_its_rule_so():
    settings = [operators("deletes", "off", "any delete")]

    assert changes_of(boxes(settings), {"any-delete": "group"}, only_required=False) == [
        (RULE + "deletes", "any delete, hold group")
    ]


def test_unticking_clears_the_operators_rule_and_switches_off_the_flows():
    settings = [
        flows("deletes", "any delete"),
        operators("gone", "any delete"),
        operators("dear", "any delete", "a > 1"),
    ]

    assert changes_of(boxes(settings), {}, only_required=False) == [
        (RULE + "deletes", "off"),
        (RULE + "gone", None),
        (RULE + "dear", None),
    ]


def test_unticking_the_operators_value_over_the_flows_own_switches_it_off():
    settings = [operators("deletes", "any delete, hold group", "any delete")]

    assert changes_of(boxes(settings), {}, only_required=False) == [(RULE + "deletes", "off")]


def test_a_new_scope_sets_every_rule_of_the_box():
    settings = [flows("deletes", "any delete"), operators("more", "any delete, hold delivery")]

    assert changes_of(boxes(settings), {"any-delete": "group"}, only_required=False) == [
        (RULE + "deletes", "any delete, hold group"),
        (RULE + "more", "any delete, hold group"),
    ]


def test_a_new_scope_leaves_a_rule_that_holds_it_already():
    settings = [flows("deletes", "any delete"), operators("more", "any delete, hold delivery")]

    assert changes_of(boxes(settings), {"any-delete": "change"}, only_required=False) == [(RULE + "more", "any delete")]


def test_ticking_never_replaces_a_rule_of_another_kind_under_the_boxs_name():
    for taken in (operators("any-delete", "amount > 1"), operators("any-delete", "off", "amount > 1")):
        assert changes_of(boxes([taken]), {"any-delete": "change"}, only_required=False) == [
            (RULE + "any-delete-2", "any delete")
        ], taken


def test_ticking_takes_the_next_free_name():
    settings = [operators("any-new", "amount > 1"), flows("any-new-2", "amount changes")]

    assert changes_of(boxes(settings), {"any-new": "change"}, only_required=False) == [(RULE + "any-new-3", "any new")]


def test_ticking_reuses_the_boxs_name_when_only_an_operators_off_is_there():
    settings = [operators("any-delete", "off")]

    assert changes_of(boxes(settings), {"any-delete": "change"}, only_required=False) == [
        (RULE + "any-delete", "any delete")
    ]


def test_ticking_leaves_a_flows_rule_the_operator_made_another_kind():
    settings = [operators("deletes", "amount < 1.00", "any delete")]

    assert changes_of(boxes(settings), {"any-delete": "change"}, only_required=False) == [
        (RULE + "any-delete", "any delete")
    ]


def test_a_scope_back_to_the_flows_own_clears_the_operators_value():
    settings = [operators("deletes", "any delete, hold group", "any delete")]

    assert changes_of(boxes(settings), {"any-delete": "change"}, only_required=False) == [(RULE + "deletes", None)]


def test_a_flow_code_box_ticks_and_unticks_by_its_own_name():
    off, on = [operators("is-odd", "off", "flow code")], [flows("is-odd", "flow code")]

    assert changes_of(boxes(off), {"code.is-odd": "change"}, only_required=False) == [(RULE + "is-odd", None)]
    assert changes_of(boxes(on), {}, only_required=False) == [(RULE + "is-odd", "off")]


def test_a_box_as_it_was_changes_nothing():
    settings = [flows("deletes", "any delete, hold group")]

    assert changes_of(boxes(settings), {"any-delete": "group"}, only_required=False) == []


def test_a_required_box_is_ticked_whatever_was_sent():
    settings = [flows("deletes", "any delete", required=True)]

    assert changes_of(boxes(settings), {}, only_required=False) == []


def test_in_no_approval_nothing_is_changed():
    assert changes_of(boxes([flows("deletes", "any delete")]), {"any-new": "change"}, only_required=True) == []


def test_with_every_box_locked_there_is_nothing_to_save():
    week = LastWeek(0, 0, {}, WouldHold(0))
    settings = [flows("deletes", "any delete")]

    assert needs_approval("/p", settings, week, "never", protected=False).can_save is False
    assert needs_approval("/p", settings, week, "exceptions", protected=False).can_save is True


def test_the_versions_sent_are_those_read_cleared_rules_included():
    week = LastWeek(0, 0, {}, WouldHold(0), rule_versions={RULE + "any-delete": 2})

    versions = dict(needs_approval("/p", [], week, "exceptions", protected=False).versions)

    assert (versions["version." + RULE + "any-delete"], versions["version." + RULE + "any-new"]) == ("2", "0")
