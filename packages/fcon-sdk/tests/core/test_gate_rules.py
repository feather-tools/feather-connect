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
    ("price change > 30%", Moves("price", Decimal(30), is_percent=True)),
    ("price change > 5.00", Moves("price", Decimal("5.00"), is_percent=False)),
    ("price < 1.00", OutOfBounds("price", "below", Decimal("1.00"))),
    ("price > 9999", OutOfBounds("price", "above", Decimal(9999))),
    ("balance < -50", OutOfBounds("balance", "below", Decimal(-50))),
    ("unit changes", Changes("unit")),
    ("any new", AnyOf("new")),
    ("any update", AnyOf("update")),
    ("any delete", AnyOf("delete")),
    ("flow code", FlowCode()),
    ("off", Off()),
    ("any delete, hold group", AnyOf("delete", scope="group")),
    ("price < 1.00, hold delivery", OutOfBounds("price", "below", Decimal("1.00"), scope="delivery")),
    ("flow code, hold delivery", FlowCode(scope="delivery")),
]


@pytest.mark.parametrize(("line", "rule"), LINES)
def test_a_line_is_read_as_its_rule(line: str, rule: Rule):
    assert read_rule(line) == rule


@pytest.mark.parametrize(("line", "rule"), LINES)
def test_a_rule_is_written_back_as_its_line(line: str, rule: Rule):
    assert str(rule) == line


EARLIER_WORDS: list[tuple[str, str]] = [
    ("price moves over 30%", "price change > 30%"),
    ("price moves over 5.00", "price change > 5.00"),
    ("price below 1.00", "price < 1.00"),
    ("price above 9999", "price > 9999"),
    ("balance below -50, hold group", "balance < -50, hold group"),
]


@pytest.mark.parametrize(("words", "symbols"), EARLIER_WORDS)
def test_a_line_in_the_earlier_words_is_read_as_the_rule_its_symbols_spell(words: str, symbols: str):
    assert read_rule(words) == read_rule(symbols)


@pytest.mark.parametrize(("words", "symbols"), EARLIER_WORDS)
def test_a_line_in_the_earlier_words_is_written_back_with_symbols(words: str, symbols: str):
    assert str(read_rule(words)) == symbols


def test_change_before_a_greater_than_is_always_the_move():
    assert read_rule("price change > 5") == Moves("price", Decimal(5), is_percent=False)


def test_a_rule_holds_only_the_change_unless_it_says_more():
    assert read_rule("any delete").scope == "change"


@pytest.mark.parametrize(
    ("typed", "canonical"),
    [
        ("  price   change  > 30%  ", "price change > 30%"),
        ("price change>30 %", "price change > 30%"),
        ("price change > 30.00%", "price change > 30%"),
        ("price change > 012.50%", "price change > 12.5%"),
        ("price  <  01.00", "price < 1.00"),
        ("price<1", "price < 1"),
        ("price>-5", "price > -5"),
        ("price < -0.00", "price < 0.00"),
        ("price change > 100%", "price change > 100%"),
        ("  price   moves  over 30 %  ", "price change > 30%"),
        ("price  above  01.00", "price > 1.00"),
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
        "price change",
        "price change >",
        "price change > a third",
        "price change > -30%",
        "price change > 1e3",
        "price change < 5",
        "price change<5",
        "price  change > -5",
        "price < 30%",
        "price > 1,000.00",
        "price >= 5",
        "price <> 5",
        "< 1.00",
        "price < NaN",
        "price < ١",  # an Arabic-Indic one: a digit, but not one the grammar spells
        "price moves over",  # the earlier words are read as strictly as the symbols
        "price moves over -30%",
        "price below 30%",
        "below 1.00",
        "any",
        "any insert",
        "off, hold group",
        "any delete, hold change",
        "any delete, hold everything",
        "any delete, hold group, hold delivery",
        "price < 1.00\nany delete",
        "price\t< 1.00",
        "price < 1234567890123456",  # 16 digits: no price, and past what a limit takes
    ],
)
def test_a_line_that_is_no_rule_is_refused(line: str):
    with pytest.raises(RuleError):
        read_rule(line)


def test_a_refusal_names_the_line_with_what_a_rule_is():
    with pytest.raises(RuleError) as refused:
        read_rule("price over 30%")

    assert str(refused.value) == (
        "'price over 30%' is not a rule: a rule is one of 'price change > 30%', 'price change > 5.00',"
        " 'price < 1.00', 'price > 9999', 'unit changes', 'any new', 'any update', 'any delete',"
        " 'flow code' or 'off'; each but 'off' may end in ', hold group' or ', hold delivery'"
    )


@pytest.mark.parametrize(
    "line", ["a" + " " * 64_000, "p" * 291 + " changes, ", "a" + " <" * 32_000, "a" + " change" * 10_000 + " <"]
)
def test_a_long_line_that_is_no_rule_is_refused_without_being_repeated(line: str):
    with pytest.raises(RuleError) as refused:
        read_rule(line)

    assert str(refused.value) == f"a rule of {len(line):,} characters is too long: a rule has at most 300"


@pytest.mark.parametrize(
    "line",
    [
        "p" * 292 + " changes",
        "p" * 400 + " changes",
        "a" + " " * 280 + "change > 5",
        "a" + " " * 280 + "< 5",
        "a" + " " * 280 + "moves over 5",
    ],
)
def test_a_long_rule_that_is_stored_is_read(line: str):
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
