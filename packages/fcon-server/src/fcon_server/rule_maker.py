"""The rule maker of a route's What waits page: a rule made by choosing its column, condition and how much waits (approval-ticks).

An operator types only the value. `rule_line` joins the choices into a line with symbols and reads it
back with the gate's own `read_rule`, so a column or value that would spell another rule, or none, is
refused (design, Threats). `rule_name` names the rule from its column and condition (decision 3), and
`made_from` gives back the choices that make a rule, to open the maker on a rule already there.
Pure: never reads a database.
"""

import re
from collections.abc import Collection
from dataclasses import dataclass

from fcon_sdk.core.gate import LONGEST_RULE, Changes, Moves, OutOfBounds, Rule, RuleError, Scope, read_rule


@dataclass(frozen=True)
class Condition:
    """A condition to choose: its key in the form, what it says, the line it makes, and how a rule's name ends with it."""

    key: str
    text: str
    line: str  # `{column}` and `{value}` filled in
    ending: str


CONDITIONS = (
    Condition("below", "is less than (<)", "{column} < {value}", "below"),
    Condition("above", "is more than (>)", "{column} > {value}", "above"),
    Condition("change-percent", "changes by more than a percentage", "{column} change > {value}%", "change"),
    Condition("change-amount", "changes by more than an amount", "{column} change > {value}", "change"),
    Condition("changes", "changes at all", "{column} changes", "changes"),
)
_BY_KEY = {each.key: each for each in CONDITIONS}

SCOPES: tuple[tuple[Scope, str], ...] = (
    ("change", "the change"),
    ("group", "its group"),
    ("delivery", "the whole delivery"),
)
_SCOPE_KEYS = {key for key, _ in SCOPES}


class MakerError(ValueError):
    """A condition, or how much waits, that is not one of the page's choices; its message lists them."""


class NotANumberError(ValueError):
    """A value typed that is no number, for a condition that takes one; its message says so in plain words."""

    def __init__(self) -> None:
        super().__init__("The value is a number, such as 30.")


# The digits a rule's limit takes (as `fcon_sdk.core.gate` reads them); only a bound may be below zero.
_AMOUNT = re.compile(r"\d{1,15}(?:\.\d{1,10})?", re.ASCII)
_BOUND = re.compile(r"-?\d{1,15}(?:\.\d{1,10})?", re.ASCII)
_NUMBER_OF = {"below": _BOUND, "above": _BOUND, "change-percent": _AMOUNT, "change-amount": _AMOUNT}


@dataclass(frozen=True)
class Made:
    """The maker's choices: the column, the condition's key, the value typed, and how much waits."""

    column: str
    condition: str
    value: str
    scope: str


def rule_line(made: Made) -> str:
    """The line the choices make, in its canonical spelling.

    Raises `MakerError` for a condition or scope not in the lists, `NotANumberError` for a value that
    is no number where the condition takes one, and `RuleError` for a line too long, or one that does
    not read back as a rule of that column, condition and scope.
    """
    condition = _BY_KEY.get(made.condition)
    if condition is None:
        raise MakerError(f"{made.condition!r} is not one of the conditions: {', '.join(e.text for e in CONDITIONS)}")
    if made.scope not in _SCOPE_KEYS:
        raise MakerError(f"{made.scope!r} is not one of what waits: {', '.join(text for _, text in SCOPES)}")
    number = _NUMBER_OF.get(condition.key)
    if number is not None and number.fullmatch(made.value.strip()) is None:
        raise NotANumberError
    line = condition.line.format(column=made.column.strip(), value=made.value.strip()).strip()
    if made.scope != "change":
        line += f", hold {made.scope}"
    if len(line) > LONGEST_RULE:
        raise RuleError(line)
    rule = read_rule(line)
    found = made_from(rule)
    if found is None or (found.column, found.condition, found.scope) != (
        made.column.strip(),
        made.condition,
        made.scope,
    ):
        raise RuleError(line)
    return str(rule)


def made_from(rule: Rule) -> Made | None:
    """The choices that make the rule; None for a rule about no column, which the maker does not make."""
    match rule:
        case Moves():
            value = rule.limit_text.removesuffix("%")
            return Made(rule.field, "change-percent" if rule.is_percent else "change-amount", value, rule.scope)
        case OutOfBounds():
            return Made(rule.field, rule.side, f"{rule.limit:f}", rule.scope)
        case Changes():
            return Made(rule.field, "changes", "", rule.scope)
        case _:
            return None


_LONGEST_NAME = 64
_NOT_IN_A_NAME = re.compile(r"[^a-z0-9]+")


def rule_name(column: str, condition: str, taken: Collection[str]) -> str:
    """A name for the rule from its column and condition, `price-change`; `-2` and up while the name is `taken`.

    The column is made into what a name can hold (`Unit Price` gives `unit-price`), shortened to fit, and
    begun with `rule-` when it does not begin with a letter.
    """
    slug = _NOT_IN_A_NAME.sub("-", column.lower()).strip("-")
    if not slug[:1].isalpha():
        slug = f"rule-{slug}".rstrip("-")
    ending = _BY_KEY[condition].ending
    suffixes = (f"-{ending}" if number == 1 else f"-{ending}-{number}" for number in range(1, len(taken) + 2))
    names = (slug[: _LONGEST_NAME - len(suffix)].rstrip("-") + suffix for suffix in suffixes)
    return next(name for name in names if name not in taken)  # one of len(taken) + 1 names is free
