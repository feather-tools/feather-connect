"""The approval gate's rules: which changes of a route wait for a person, and why (approval-gate; ADR 0048).

A route's rules are settings, each one line of text, the same from the flow and from the operator
(design decision 5): `read_rule` reads one, `str` writes it in its one canonical spelling. The
worker and the in-memory engine judge with these same rules, on each piece as it would be sent.
Pure rules: never reads a database or the clock, and never logs, since a reason holds record values.
"""

import re
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from fractions import Fraction
from typing import Literal, assert_never, cast

from fcon_sdk.changes import Op, Record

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


class NoRecord(Enum):
    """What the hub knows of a record at the destination when it has none to compare a change with."""

    NOT_THERE = "not there"  # the destination says it lacks it, or the route never sent it
    NOT_KNOWN = "not known"  # it is there, but nothing says what it holds


@dataclass(frozen=True)
class Piece:
    """A change as the route would send it, beside what the destination has now, as far as known.

    `record` holds only the fields the change sends. `preconditions` names the route's own
    preconditions that said a person must approve it.
    """

    op: Op
    record: Record | None
    current: Record | NoRecord
    preconditions: frozenset[str] = frozenset()


def why_held(name: str, rule: Rule, piece: Piece) -> str | None:
    """Why the rule, named `name` on its route, holds the piece, as the approver reads it; None when it does not.

    The reason holds the record's own values, so it is record data. A rule about a number holds a
    change whose field is no number, or is missing, and never raises for one.
    """
    match rule:
        case Off():
            return None
        case FlowCode():
            return "the flow's code says a person must approve it" if name in piece.preconditions else None
        case AnyOf():
            return _SENT_REASONS[rule.what] if rule.what == _sent(piece) else None
        case Moves() | OutOfBounds() | Changes() if piece.op == "delete":
            return None  # what a delete carries is the record's last content, not a value to send
        case Moves():
            return _why_moves(rule, piece)
        case OutOfBounds():
            return _why_out_of_bounds(rule, piece)
        case Changes():
            return _why_changes(rule, piece)
        case _:  # pragma: no cover - every rule is above
            assert_never(rule)


_SENT_REASONS: dict[Sent, str] = {
    "new": "is new at the destination",
    "update": "would be updated",
    "delete": "would be deleted",
}


def _sent(piece: Piece) -> Sent:
    """What the piece does at the destination; a record there whose content is not known is updated."""
    if piece.op == "delete":
        return "delete"
    return "new" if piece.current is NoRecord.NOT_THERE else "update"


_MISSING = object()  # a field a record does not have, which is not one holding None


def _earlier(piece: Piece, field: str) -> object:
    """What the field holds at the destination, or `_MISSING` when no record, or no such field, is known there."""
    return _MISSING if isinstance(piece.current, NoRecord) else piece.current.get(field, _MISSING)


def _why_moves(rule: Moves, piece: Piece) -> str | None:
    """Why a number that moves too far waits: how far it moves, or that there is no number to tell it from."""
    value, earlier = (piece.record or {}).get(rule.field), _earlier(piece, rule.field)
    new = _number(value)
    if new is None:
        return _why_no_number(rule.field, value)
    if earlier is _MISSING or earlier is None:
        return f"{rule.field} has no earlier value to compare with"
    old = _number(earlier)
    if old is None:
        return f"{rule.field} was {_shown(earlier)}, not a number"
    # As fractions, since a Decimal sum is rounded to 28 digits. From zero, any move is over every percentage.
    moved, over = abs(Fraction(new) - Fraction(old)), Fraction(rule.over)
    if moved <= (over * abs(Fraction(old)) / 100 if rule.is_percent else over):
        return None
    return f"{rule.field} moves from {_shown(earlier)} to {_shown(value)}, more than {rule.limit_text}"


def _why_out_of_bounds(rule: OutOfBounds, piece: Piece) -> str | None:
    """Why a number past its limit waits, or a value that is no number."""
    value = (piece.record or {}).get(rule.field)
    number = _number(value)
    if number is None:
        return _why_no_number(rule.field, value)
    is_past = number < rule.limit if rule.side == "below" else number > rule.limit
    return f"{rule.field} is {_shown(value)}, {rule.side} {_number_text(rule.limit)}" if is_past else None


def _why_changes(rule: Changes, piece: Piece) -> str | None:
    """Why a field with a new value waits; one the piece does not send stays as it is at the destination."""
    value, earlier = (piece.record or {}).get(rule.field, _MISSING), _earlier(piece, rule.field)
    if value is _MISSING:
        return None
    if earlier is _MISSING:
        return f"{rule.field} has no earlier value to compare with"
    return None if _is_same(earlier, value) else f"{rule.field} changes from {_shown(earlier)} to {_shown(value)}"


def _why_no_number(field: str, value: object) -> str:
    """Why a change waits whose field, under a rule about numbers, holds none."""
    return f"{field} has no value to compare" if value is None else f"{field} is {_shown(value)}, not a number"


_NUMBER_AS_TEXT = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d{1,4})?", re.ASCII)
# A number with more digits than this, before or after its point, is none a flow sends; reckoning
# exactly with one such as 1e999999999 would take all the memory there is.
_MOST_DIGITS = 1000


def _number(value: object) -> Decimal | None:
    """The number a field holds, exactly, or None when it holds none the gate can reckon with.

    A float is the number its shortest spelling shows, as people see it (0.1, not its binary
    0.1000000000000000055). A text counts when it spells a plain number; one with thousands
    separators, true or false, NaN and infinity do not.
    """
    match value:
        case Decimal():
            number = value
        case bool():
            return None
        case int() if value.bit_length() < 4 * _MOST_DIGITS:
            number = Decimal(value)
        case float():
            number = Decimal(repr(value))
        case str() if _NUMBER_AS_TEXT.fullmatch(value.strip()):
            number = Decimal(value.strip())
        case _:
            return None
    return number if _is_reckonable(number) else None


def _is_reckonable(number: Decimal) -> bool:
    """Whether the number is finite and no longer than `_MOST_DIGITS` on either side of its point."""
    exponent = number.as_tuple().exponent
    return isinstance(exponent, int) and exponent >= -_MOST_DIGITS and number.adjusted() <= _MOST_DIGITS


def _shown(value: object) -> str:
    """A value as a reason shows it: a number in plain digits with its own places, a text as it is."""
    match value:
        case None:
            return "nothing"
        case "":
            return "an empty text"
        case bool():
            return str(value).lower()
        case Decimal() if _is_reckonable(value):
            return f"{value:f}"
        case int() if value.bit_length() >= 4 * _MOST_DIGITS:  # Python refuses to spell a longer one
            return "a whole number too long to show"
        case _:
            return str(value)


def _is_same(earlier: object, value: object) -> bool:
    """Whether two values are the same whatever their types: 100 and 100.00 are, the texts 007 and 7 are not."""
    if isinstance(earlier, str) and isinstance(value, str):
        return earlier == value
    numbers = _number(earlier), _number(value)
    if None not in numbers:
        return numbers[0] == numbers[1]
    if isinstance(earlier, Decimal | float) or isinstance(value, Decimal | float):
        return str(earlier) == str(value)  # NaN is not equal to itself, and comparing a signalling one raises
    return earlier == value
