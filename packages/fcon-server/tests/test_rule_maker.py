"""The rule maker of the What waits page: the line its choices make, the name it gives, and the choices a rule makes (approval-ticks, decision 3).

Pure: no database.
"""

import pytest

from fcon_sdk.core.gate import RuleError, read_rule
from fcon_server.rule_maker import (
    CONDITIONS,
    SCOPES,
    Made,
    MakerError,
    NotANumberError,
    made_from,
    rule_line,
    rule_name,
)
from fcon_server.rule_maker_views import FIELDS_WITHHELD, maker


@pytest.mark.parametrize(
    ("condition", "value", "scope", "line"),
    [
        ("below", "1.00", "change", "price < 1.00"),
        ("above", "9999", "change", "price > 9999"),
        ("change-percent", "50", "change", "price change > 50%"),
        ("change-amount", "5.00", "group", "price change > 5.00, hold group"),
        ("changes", "", "delivery", "price changes, hold delivery"),
        ("changes", "ignored", "change", "price changes"),
    ],
)
def test_each_condition_makes_its_line(condition: str, value: str, scope: str, line: str):
    assert rule_line(Made("price", condition, value, scope)) == line


def test_the_line_is_given_in_its_canonical_spelling():
    assert rule_line(Made(" price ", "change-percent", " 30.0 ", "change")) == "price change > 30%"


@pytest.mark.parametrize(("condition", "scope"), [("between", "change"), ("below", "everything")])
def test_a_condition_or_scope_not_in_the_lists_is_refused(condition: str, scope: str):
    with pytest.raises(MakerError, match="is not one of"):
        rule_line(Made("price", condition, "1", scope))


@pytest.mark.parametrize(
    ("column", "condition", "value"),
    [
        ("price < 2", "below", "1"),
        ("price change", "below", "1"),
        ("price change", "above", "1"),
        ("", "change-amount", "1"),
        ("", "changes", ""),
    ],
)
def test_choices_that_do_not_read_back_as_that_rule_are_refused(column: str, condition: str, value: str):
    with pytest.raises(RuleError):
        rule_line(Made(column, condition, value, "change"))


def test_a_line_too_long_is_refused_saying_so():
    with pytest.raises(RuleError, match="too long"):
        rule_line(Made("p" * 300, "below", "1", "change"))


@pytest.mark.parametrize(
    ("column", "condition", "name"),
    [
        ("price", "change-percent", "price-change"),
        ("price", "change-amount", "price-change"),
        ("price", "below", "price-below"),
        ("price", "above", "price-above"),
        ("unit", "changes", "unit-changes"),
        ("Unit Price (EUR)", "below", "unit-price-eur-below"),
        ("2nd", "below", "rule-2nd-below"),
        ("€", "below", "rule-below"),
    ],
)
def test_the_name_comes_from_the_column_and_condition(column: str, condition: str, name: str):
    assert rule_name(column, condition, taken=()) == name


def test_a_name_taken_gets_the_next_number():
    assert rule_name("price", "below", taken={"price-below", "price-below-2"}) == "price-below-3"


def test_a_long_column_still_makes_a_rule_name():
    name = rule_name("a" * 300, "changes", taken={"a" * 56 + "-changes"})

    assert (len(name), name.endswith("-changes-2")) == (64, True)


@pytest.mark.parametrize(
    ("line", "made"),
    [
        ("price change > 30%", Made("price", "change-percent", "30", "change")),
        ("price change > 5.00, hold group", Made("price", "change-amount", "5.00", "group")),
        ("price < 1.00", Made("price", "below", "1.00", "change")),
        ("price > 9999, hold delivery", Made("price", "above", "9999", "delivery")),
        ("unit changes", Made("unit", "changes", "", "change")),
    ],
)
def test_a_rule_gives_back_the_choices_that_make_it(line: str, made: Made):
    assert made_from(read_rule(line)) == made
    assert rule_line(made) == line


@pytest.mark.parametrize("line", ["any new", "flow code", "off"])
def test_a_rule_not_about_a_column_gives_no_choices(line: str):
    assert made_from(read_rule(line)) is None


def test_the_lists_say_what_each_choice_is():
    assert [each.text for each in CONDITIONS] == [
        "is less than (<)",
        "is more than (>)",
        "changes by more than a percentage",
        "changes by more than an amount",
        "changes at all",
    ]
    assert dict(SCOPES) == {"change": "the change", "group": "its group", "delivery": "the whole delivery"}


def test_the_maker_says_why_the_column_is_typed_when_the_fields_are_withheld():
    shown = maker("/routes/shop/what-waits", None, None, None, None, None)

    assert (shown.columns, shown.column_detail) == ((), FIELDS_WITHHELD)


def test_the_maker_keeps_a_column_nothing_sent_among_those_sent():
    shown = maker(
        "/routes/shop/what-waits", frozenset({"price"}), Made("PRICE", "below", "1", "change"), None, None, None
    )

    assert ([each.value for each in shown.columns], shown.column_detail) == (["PRICE", "price"], None)


@pytest.mark.parametrize(
    ("condition", "value"),
    [
        ("below", ""),
        ("below", "cheap"),
        ("change-percent", "30%"),
        ("change-amount", "-5"),
        ("above", "1e3"),
        ("below", "1, hold delivery"),
    ],
)
def test_a_value_that_is_no_number_is_refused_saying_so(condition: str, value: str):
    with pytest.raises(NotANumberError, match=r"^The value is a number, such as 30\.$"):
        rule_line(Made("price", condition, value, "change"))


def test_a_limit_below_zero_is_a_number():
    assert rule_line(Made("price", "below", "-1.5", "change")) == "price < -1.5"
