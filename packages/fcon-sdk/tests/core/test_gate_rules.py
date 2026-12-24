"""A route's approval rules as one line of text (`fcon_sdk.core.gate`; approval-gate, design decision 5)."""

import random
from decimal import Decimal

import pytest

from fcon_sdk.core.gate import (
    AnyOf,
    Changes,
    FlowCode,
    Moves,
    Off,
    OutOfBounds,
    Rule,
    RuleError,
    Scope,
    read_rule,
)

LINES: list[tuple[str, Rule]] = [
    ("price moves over 30%", Moves("price", Decimal(30), is_percent=True)),
    ("price moves over 5.00", Moves("price", Decimal("5.00"), is_percent=False)),
    ("price below 1.00", OutOfBounds("price", "below", Decimal("1.00"))),
    ("price above 9999", OutOfBounds("price", "above", Decimal(9999))),
    ("balance below -50", OutOfBounds("balance", "below", Decimal(-50))),
    ("unit changes", Changes("unit")),
    ("any new", AnyOf("new")),
    ("any update", AnyOf("update")),
    ("any delete", AnyOf("delete")),
    ("flow code", FlowCode()),
    ("off", Off()),
    ("any delete, hold group", AnyOf("delete", scope="group")),
    ("price below 1.00, hold delivery", OutOfBounds("price", "below", Decimal("1.00"), scope="delivery")),
    ("flow code, hold delivery", FlowCode(scope="delivery")),
]


@pytest.mark.parametrize(("line", "rule"), LINES)
def test_a_line_is_read_as_its_rule(line: str, rule: Rule):
    assert read_rule(line) == rule


@pytest.mark.parametrize(("line", "rule"), LINES)
def test_a_rule_is_written_back_as_its_line(line: str, rule: Rule):
    assert str(rule) == line


def test_a_rule_holds_only_the_change_unless_it_says_more():
    assert read_rule("any delete").scope == "change"


@pytest.mark.parametrize(
    ("typed", "canonical"),
    [
        ("  price   moves  over 30%  ", "price moves over 30%"),
        ("price moves over 30 %", "price moves over 30%"),
        ("price moves over 30.00%", "price moves over 30%"),
        ("price moves over 012.50%", "price moves over 12.5%"),
        ("price  below  01.00", "price below 1.00"),
        ("price below -0.00", "price below 0.00"),
        ("price moves over 100%", "price moves over 100%"),
        ("any  delete ,hold   group", "any delete, hold group"),
    ],
)
def test_a_line_typed_loosely_has_one_canonical_spelling(typed: str, canonical: str):
    assert str(read_rule(typed)) == canonical


def test_a_fields_name_keeps_its_own_spaces():
    assert read_rule("unit  of  sale changes") == Changes("unit  of  sale")


@pytest.mark.parametrize(
    "line",
    [
        "",
        "price",
        "price over 30%",
        "price moves over",
        "price moves over a third",
        "price moves over -30%",
        "price moves over 1e3",
        "price below 30%",
        "price below 1,000.00",
        "price below NaN",
        "price below ١",  # an Arabic-Indic one: a digit, but not one the grammar spells
        "below 1.00",
        "any",
        "any insert",
        "off, hold group",
        "any delete, hold change",
        "any delete, hold everything",
        "any delete, hold group, hold delivery",
        "price below 1.00\nany delete",
        "price\tbelow 1.00",
        "price below 1234567890123456",  # 16 digits: no price, and past what a limit takes
    ],
)
def test_a_line_that_is_no_rule_is_refused(line: str):
    with pytest.raises(RuleError):
        read_rule(line)


def test_a_refusal_names_the_line_with_what_a_rule_is():
    with pytest.raises(RuleError) as refused:
        read_rule("price over 30%")

    assert str(refused.value) == (
        "'price over 30%' is not a rule: a rule is one of 'price moves over 30%', 'price moves over 5.00',"
        " 'price below 1.00', 'price above 9999', 'unit changes', 'any new', 'any update', 'any delete',"
        " 'flow code' or 'off'; each but 'off' may end in ', hold group' or ', hold delivery'"
    )


@pytest.mark.parametrize("line", ["a" + " " * 64_000, "price changes" + " " * 300, "p" * 291 + " changes, "])
def test_a_line_longer_than_a_rule_is_refused_without_being_looked_into(line: str):
    with pytest.raises(RuleError) as refused:
        read_rule(line)

    assert str(refused.value) == f"a rule of {len(line):,} characters is too long: a rule has at most 300"


@pytest.mark.parametrize("line", ["p" * 292 + " changes", "a" + " " * 280 + "moves over 5"])
def test_a_line_as_long_as_a_rule_can_be_is_read(line: str):
    assert read_rule(line) is not None


def test_every_rules_spelling_reads_back_as_the_same_rule():
    """The property over 2,000 rules made up from a fixed seed: writing then reading gives the rule back."""
    pick = random.Random(171)  # noqa: S311  # made-up cases, no secret
    fields = ["price", "unit of sale", "above", "any", "Größe", "a, b", "x below 3"]

    def number() -> Decimal:
        return Decimal(pick.randrange(10**6)).scaleb(-pick.randrange(4))

    for _ in range(2000):
        field = pick.choice(fields)
        scope: Scope = pick.choice(("change", "group", "delivery"))
        rules: list[Rule] = [
            Moves(field, number(), is_percent=pick.random() < 0.5, scope=scope),
            OutOfBounds(field, pick.choice(("below", "above")), number() - 500, scope=scope),
            Changes(field, scope=scope),
            AnyOf(pick.choice(("new", "update", "delete")), scope=scope),
            FlowCode(scope=scope),
        ]
        rule = pick.choice(rules)
        assert read_rule(str(rule)) == rule
