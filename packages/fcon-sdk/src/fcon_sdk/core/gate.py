"""The approval gate's rules: which changes of a route wait for a person, and why (approval-gate; ADR 0048).

A route's rules are settings, each one line of text, the same from the flow and from the operator
(design decision 5): `read_rule` reads one, `str` writes it in its one canonical spelling. The
worker and the in-memory engine judge with these same rules, on each piece as it would be sent.
Pure rules: never reads a database or the clock, and never logs, since a reason holds record values.
"""

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, cast

type Scope = Literal["change", "group", "delivery"]
"""How much waits when a rule matches: the change, its whole group, or the whole delivery."""
type Side = Literal["below", "above"]
type Sent = Literal["new", "update", "delete"]
"""What a change does at the destination: adds a record, updates one, or deletes one."""

WHAT_A_RULE_IS = (
    "one of 'price moves over 30%', 'price moves over 5.00', 'price below 1.00', 'price above 9999',"
    " 'unit changes', 'any new', 'any update', 'any delete', 'flow code' or 'off';"
    " each but 'off' may end in ', hold group' or ', hold delivery'"
)

_SCOPE = re.compile(r"(?P<rule>.*?) *, *hold +(?P<scope>group|delivery)")
# A limit's digits are bounded: more of them is a typing mistake.
_NUMBER = r"\d{1,15}(?:\.\d{1,10})?"
_MOVES = re.compile(rf"(?P<field>.+?) +moves +over +(?P<over>{_NUMBER})(?P<percent> *%)?", re.ASCII)
_OUT_OF_BOUNDS = re.compile(rf"(?P<field>.+?) +(?P<side>below|above) +(?P<limit>-?{_NUMBER})", re.ASCII)
_CHANGES = re.compile(r"(?P<field>.+?) +changes")
_ANY_OF = re.compile(r"any +(?P<what>new|update|delete)")
_FLOW_CODE = re.compile(r"flow +code")


class RuleError(ValueError):
    """A text that is not a rule; its message says what one is."""

    def __init__(self, text: str) -> None:
        super().__init__(f"{text!r} is not a rule: a rule is {WHAT_A_RULE_IS}")


def _number_text(number: Decimal) -> str:
    """A number in plain digits with the places it was given, never an exponent: `1.00`."""
    return f"{number.copy_abs() if number.is_zero() else number:f}"


def _percent_text(percent: Decimal) -> str:
    """A percentage without zeros that say nothing: `30%`, `12.5%`."""
    digits = _number_text(percent)
    return (digits.rstrip("0").rstrip(".") if "." in digits else digits) + "%"


@dataclass(frozen=True, kw_only=True)
class _Scoped:
    """What every rule has: how much waits when it matches."""

    scope: Scope = "change"

    def _spelled(self, rule: str) -> str:
        """The rule's line: `rule`, and how much it holds when that is more than the change."""
        return rule if self.scope == "change" else f"{rule}, hold {self.scope}"


@dataclass(frozen=True)
class Moves(_Scoped):
    """Holds a number that moves, up or down, by more than `over`: a percentage of its earlier value, or an amount."""

    field: str
    over: Decimal
    is_percent: bool

    def __str__(self) -> str:
        return self._spelled(f"{self.field} moves over {self.limit_text}")

    @property
    def limit_text(self) -> str:
        """The limit as people read it: `30%`, or `5.00`."""
        return _percent_text(self.over) if self.is_percent else _number_text(self.over)


@dataclass(frozen=True)
class OutOfBounds(_Scoped):
    """Holds a number below, or above, a limit."""

    field: str
    side: Side
    limit: Decimal

    def __str__(self) -> str:
        return self._spelled(f"{self.field} {self.side} {_number_text(self.limit)}")


@dataclass(frozen=True)
class Changes(_Scoped):
    """Holds any change of a field."""

    field: str

    def __str__(self) -> str:
        return self._spelled(f"{self.field} changes")


@dataclass(frozen=True)
class AnyOf(_Scoped):
    """Holds every new record, every update or every delete."""

    what: Sent

    def __str__(self) -> str:
        return self._spelled(f"any {self.what}")


@dataclass(frozen=True)
class FlowCode(_Scoped):
    """Holds what the flow's own code, the precondition of the rule's name, says a person must approve."""

    def __str__(self) -> str:
        return self._spelled("flow code")


@dataclass(frozen=True)
class Off(_Scoped):
    """Holds nothing: a rule switched off, so its scope says nothing."""

    def __str__(self) -> str:
        return "off"


type Rule = Moves | OutOfBounds | Changes | AnyOf | FlowCode | Off


def read_rule(text: str) -> Rule:
    """The rule a line spells; raises `RuleError`, saying what a rule is, for anything else.

    Spaces around words are free, except inside a field's name, which is kept as it is written.
    """
    line = text.strip()
    if not line.isprintable():  # one line, with no tab or control character a list would show wrongly
        raise RuleError(text)
    if line == "off":
        return Off()
    held = _SCOPE.fullmatch(line)
    rule = _read_scoped(line, "change") if held is None else _read_scoped(held["rule"], cast(Scope, held["scope"]))
    if rule is None:
        raise RuleError(text)
    return rule


def _read_scoped(rule: str, scope: Scope) -> Rule | None:
    """The rule `rule` spells, a line without its scope, holding `scope`; None when it spells none."""
    if found := _ANY_OF.fullmatch(rule):
        return AnyOf(cast(Sent, found["what"]), scope=scope)
    if _FLOW_CODE.fullmatch(rule):
        return FlowCode(scope=scope)
    if found := _MOVES.fullmatch(rule):
        return Moves(found["field"], Decimal(found["over"]), is_percent=found["percent"] is not None, scope=scope)
    if found := _OUT_OF_BOUNDS.fullmatch(rule):
        return OutOfBounds(found["field"], cast(Side, found["side"]), Decimal(found["limit"]), scope=scope)
    if found := _CHANGES.fullmatch(rule):
        return Changes(found["field"], scope=scope)
    return None
