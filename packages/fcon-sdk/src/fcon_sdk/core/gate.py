"""The approval gate's rules: which changes of a route wait for a person, and why (approval-gate; ADR 0049).

A route's rules are settings, each one line of text, the same from the flow and from the operator
(design decision 5): `read_rule` reads one, `str` writes it in its one canonical spelling, with symbols
such as `price change > 30%` and `price < 1.00` (ADR 0058). The
worker and the in-memory engine judge with these same rules, on each piece as it would be sent:
`why_held` says why a rule holds one, `why_mass_delete` why a delivery's deletes wait. A required
rule can only be made stricter: `is_as_strict` and `limits_are_as_strict` check an operator's
value, and `stricter_rule` and `stricter_limits` give what applies when a delivery is judged.
Pure rules: never reads a database or the clock, and never logs, since a reason holds record values.
"""

import re
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum
from fractions import Fraction
from typing import Literal, assert_never, cast

from fcon_sdk.changes import Op, Record

type Mode = Literal["exceptions", "every-record", "every-delivery", "by-group", "never", "watch"]
"""What waits on a route: `exceptions`, what a rule or the mass-delete limits hold; `never` and `watch`, only what a
required rule holds, `watch` counting the rest; the others, every change, decided one by one or together."""

MODES: tuple[Mode, ...] = ("exceptions", "every-record", "every-delivery", "by-group", "never", "watch")
_EARLIER_MODES: dict[str, Mode] = {"always": "every-delivery", "per-record": "every-record"}  # still taken

type Scope = Literal["change", "group", "delivery"]
"""How much waits when a rule matches: the change, its whole group, or the whole delivery."""
type Side = Literal["below", "above"]
type Sent = Literal["new", "update", "delete"]
"""What a change does at the destination: adds a record, updates one, or deletes one."""

WHAT_A_RULE_IS = (
    "one of 'price change > 30%', 'price change > 5.00', 'price < 1.00', 'price > 9999',"
    " 'unit changes', 'any new', 'any update', 'any delete', 'flow code' or 'off';"
    " each but 'off' may end in ', hold group' or ', hold delivery'"
)

LONGEST_RULE = 300  # characters of the spelling of a rule that is set: a field's name with room for the rest

# What comes before a run of spaces never ends in one, and the run is taken whole (`++`), so a line of many
# spaces is tried from one place, not from each of them.
_SCOPE = re.compile(r"(?P<rule>.*?)(?<! ) *+, *+hold ++(?P<scope>group|delivery)")
# A limit's digits are bounded: more of them is a typing mistake.
_NUMBER = r"\d{1,15}(?:\.\d{1,10})?"
# A field compared with a symbol has none in its name, and `change >` after a field is always the move, so a
# field whose name ends in " change" takes no bound: `price change < 5` is no rule.
_MOVES = re.compile(rf"(?P<field>[^<>]+?)(?<! ) ++change *+> *+(?P<over>{_NUMBER})(?P<percent> *+%)?", re.ASCII)
_OUT_OF_BOUNDS = re.compile(
    rf"(?P<field>[^<>]+?)(?<! )(?<! change) *+(?P<sign>[<>]) *+(?P<limit>-?{_NUMBER})", re.ASCII
)
# The words an earlier version wrote, `price moves over 30%`, `price below 1.00` and `price above 9999`: still
# read, so a line stored or a package built before ADR 0058 keeps its rule, but never written nor listed.
_MOVES_IN_WORDS = re.compile(rf"(?P<field>.+?)(?<! ) ++moves ++over ++(?P<over>{_NUMBER})(?P<percent> *%)?", re.ASCII)
_OUT_OF_BOUNDS_IN_WORDS = re.compile(
    rf"(?P<field>.+?)(?<! ) ++(?P<side>below|above) ++(?P<limit>-?{_NUMBER})", re.ASCII
)
_SIDES: dict[str, Side] = {"<": "below", ">": "above"}
_CHANGES = re.compile(r"(?P<field>.+?)(?<! ) ++changes")
_ANY_OF = re.compile(r"any +(?P<what>new|update|delete)")
_FLOW_CODE = re.compile(r"flow +code")


class ModeError(ValueError):
    """A text that is not an approval mode; its message lists them."""

    def __init__(self, text: str) -> None:
        super().__init__(f"{text!r} is not an approval mode: it is one of {', '.join(MODES[:-1])} or {MODES[-1]}")


def read_mode(text: str) -> Mode:
    """The mode a text names, an earlier version's `always` and `per-record` included; raises `ModeError` for no mode."""
    for mode in MODES:
        if mode == text:
            return mode
    if text in _EARLIER_MODES:
        return _EARLIER_MODES[text]
    raise ModeError(text)


class RuleError(ValueError):
    """A text that is not a rule; its message says what one is, or how long one can be."""

    def __init__(self, text: str) -> None:
        if len(text) > LONGEST_RULE:
            super().__init__(f"a rule of {len(text):,} characters is too long: a rule has at most {LONGEST_RULE}")
        else:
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
        return self._spelled(f"{self.field} change > {self.limit_text}")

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
        sign = "<" if self.side == "below" else ">"
        return self._spelled(f"{self.field} {sign} {_number_text(self.limit)}")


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

    Spaces around words and symbols are free, except inside a field's name, which is kept as it is
    written. The words of an earlier version (`price moves over 30%`, `price below 1.00`) are read as the
    rule their symbols spell. A rule longer than `LONGEST_RULE` is read too: the limit is of what may be
    set, not of what is stored.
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
    if found := _MOVES.fullmatch(rule) or _MOVES_IN_WORDS.fullmatch(rule):
        return Moves(found["field"], Decimal(found["over"]), is_percent=found["percent"] is not None, scope=scope)
    if found := _OUT_OF_BOUNDS.fullmatch(rule):
        return OutOfBounds(found["field"], _SIDES[found["sign"]], Decimal(found["limit"]), scope=scope)
    if found := _OUT_OF_BOUNDS_IN_WORDS.fullmatch(rule):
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

    The reason holds the record's own values, so it is record data. A rule about a field lets go a
    change that doesn't send it, and one that compares lets go a record new at the destination: there
    is nothing to compare (owner, 23-Dec-2026). A rule about a number holds a change whose field is
    sent empty or is no number, and never raises for one.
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
        case Moves() | OutOfBounds() | Changes() if rule.field not in (piece.record or {}):
            return None  # the destination keeps the value it has
        case Moves() | Changes() if piece.current is NoRecord.NOT_THERE:
            return None  # `any new` is the rule for new records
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
    new = number_in(value)
    if new is None:
        return _why_no_number(rule.field, value)
    if earlier is _MISSING or earlier is None:
        return f"{rule.field} has no earlier value to compare with"
    old = number_in(earlier)
    if old is None:
        return f"{rule.field} was {value_text(earlier)}, not a number"
    # As fractions, since a Decimal sum is rounded to 28 digits. From zero, any move is over every percentage.
    moved, over = abs(Fraction(new) - Fraction(old)), Fraction(rule.over)
    if moved <= (over * abs(Fraction(old)) / 100 if rule.is_percent else over):
        return None
    return f"{rule.field} moves from {value_text(earlier)} to {value_text(value)}, more than {rule.limit_text}"


def _why_out_of_bounds(rule: OutOfBounds, piece: Piece) -> str | None:
    """Why a number past its limit waits, or a value that is no number."""
    value = (piece.record or {}).get(rule.field)
    number = number_in(value)
    if number is None:
        return _why_no_number(rule.field, value)
    is_past = number < rule.limit if rule.side == "below" else number > rule.limit
    return f"{rule.field} is {value_text(value)}, {rule.side} {_number_text(rule.limit)}" if is_past else None


def _why_changes(rule: Changes, piece: Piece) -> str | None:
    """Why a field with a new value waits, or one whose value at the destination is not known."""
    value, earlier = (piece.record or {}).get(rule.field), _earlier(piece, rule.field)
    if earlier is _MISSING:
        return f"{rule.field} has no earlier value to compare with"
    return (
        None if is_same(earlier, value) else f"{rule.field} changes from {value_text(earlier)} to {value_text(value)}"
    )


def _why_no_number(field: str, value: object) -> str:
    """Why a change waits whose field, under a rule about numbers, holds none."""
    return f"{field} has no value to compare" if value is None else f"{field} is {value_text(value)}, not a number"


_NUMBER_AS_TEXT = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d{1,4})?", re.ASCII)
# A number with more digits than this, before or after its point, is none a flow sends; reckoning
# exactly with one such as 1e999999999 would take all the memory there is.
_MOST_DIGITS = 1000


def number_in(value: object) -> Decimal | None:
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


def value_text(value: object) -> str:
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


def is_same(earlier: object, value: object) -> bool:
    """Whether two values are the same whatever their types: 100 and 100.00 are, the texts 007 and 7 are not.

    A destination may keep a date sent as text in a column of dates, and the ledger keeps a date
    and a decimal as text, inside a list or an object too: none of these is a change.
    """
    match earlier, value:
        case str(), str():
            return earlier == value
        case (date(), _) | (_, date()):  # a time with its date is a date too
            moment = _moment(earlier)
            return moment is not None and moment == _moment(value)
        case dict(), dict():
            olds, news = cast(dict[str, object], earlier), cast(dict[str, object], value)
            return olds.keys() == news.keys() and all(is_same(olds[name], news[name]) for name in olds)
        case list(), list():
            items, others = cast(list[object], earlier), cast(list[object], value)
            return len(items) == len(others) and all(map(is_same, items, others, strict=True))
        case _:
            return _is_same_plain(earlier, value)


def _moment(value: object) -> datetime | None:
    """The moment a date, a time or its ISO 8601 text means, or None for anything else: a date is its midnight, no zone means UTC."""
    match value:
        case datetime():
            return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        case date():
            return datetime(value.year, value.month, value.day, tzinfo=UTC)
        case str():
            try:
                return _moment(datetime.fromisoformat(value))
            except ValueError:
                return None
        case _:
            return None


def _is_same_plain(earlier: object, value: object) -> bool:
    """Whether two values, not both texts nor either a date, are the same: as numbers when both are."""
    numbers = number_in(earlier), number_in(value)
    if None not in numbers:
        return numbers[0] == numbers[1]
    if isinstance(earlier, Decimal | float) or isinstance(value, Decimal | float):
        return str(earlier) == str(value)  # NaN is not equal to itself, and comparing a signalling one raises
    return earlier == value


_WIDEST: dict[Scope, int] = {"change": 0, "group": 1, "delivery": 2}


def is_as_strict(rule: Rule, required: Rule) -> bool:
    """Whether `rule` holds at least all that `required` does, and as much around it.

    Only two rules of one kind about one field compare, a percentage never with an amount: for any
    other two the answer is no, even where one happens to hold more.
    """
    return _matches_as_much(rule, required) and _WIDEST[rule.scope] >= _WIDEST[required.scope]


def _matches_as_much(rule: Rule, required: Rule) -> bool:
    """Whether every change `required` matches, `rule` matches too, whatever each then holds."""
    match rule, required:
        case _, Off():
            return True
        case Moves(), Moves():
            same_measure = (rule.field, rule.is_percent) == (required.field, required.is_percent)
            return same_measure and rule.over <= required.over
        case OutOfBounds(), OutOfBounds():
            if (rule.field, rule.side) != (required.field, required.side):
                return False
            return rule.limit >= required.limit if rule.side == "below" else rule.limit <= required.limit
        case _:
            return replace(rule, scope=required.scope) == required


def stricter_rule(flows: Rule, operators: Rule) -> Rule:
    """The rule that applies when the flow requires `flows` and the operator set `operators` in its place.

    The one that matches more, holding as much as either asks. Where the two don't compare, as after
    a new version of the flow changed the rule's kind, it is the flow's: the one it requires.
    """
    if _matches_as_much(operators, flows):
        stricter = operators
    elif _matches_as_much(flows, operators):
        stricter = flows
    else:
        return flows
    return replace(stricter, scope=max(flows.scope, operators.scope, key=_WIDEST.__getitem__))


@dataclass(frozen=True)
class MassDelete:
    """What a mass delete is: over `number` records, over `percent` of what the destination has, or over both.

    `when` says whether passing either limit is enough or both are needed; a limit of None is not
    set, and with neither set nothing is a mass delete. Fewer deletes than `least` never are one.
    """

    number: int | None = 100
    percent: Decimal | None = Decimal(10)
    when: Literal["either", "both"] = "either"
    least: int = 10

    @property
    def needs_both(self) -> bool:
        """Whether both limits are set and have to be passed."""
        return self.when == "both" and self.number is not None and self.percent is not None

    def ways(self) -> list[tuple[int, Decimal]]:
        """The ways to be a mass delete: each a number of records and a percentage, both to be passed.

        The smallest number that counts is part of each way's number, so two sets of limits compare
        way by way. More than everything can't be deleted, so a share of 100% or more is no way.
        """
        below_least = max(self.least - 1, 0)
        by_number = [] if self.number is None else [(max(self.number, below_least), Decimal(0))]
        by_share = [] if self.percent is None else [(below_least, self.percent)]
        ways = [(by_number[0][0], by_share[0][1])] if self.needs_both else by_number + by_share
        return [(over, percent) for over, percent in ways if percent < 100]


def why_mass_delete(limits: MassDelete, deletes: int, held: int) -> str | None:
    """Why a delivery's deletes wait, out of the records the destination holds in the slice; None when they may go."""
    is_mass_delete = any(
        deletes > number and deletes * 100 > Fraction(percent) * held for number, percent in limits.ways()
    )
    return f"would delete {deletes} of {held} records" if is_mass_delete else None


def limits_are_as_strict(limits: MassDelete, required: MassDelete) -> bool:
    """Whether `limits` hold every delivery `required` does: each way to pass the required ones passes one of these."""
    return all(
        any(number <= required_number and percent <= required_percent for number, percent in limits.ways())
        for required_number, required_percent in required.ways()
    )


def stricter_limits(flows: MassDelete, operators: MassDelete) -> MassDelete:
    """The limits that apply when the flow requires `flows` and the operator set `operators`: the stricter of the two.

    When each is stricter in part, the lower of each limit applies, so what either would hold is held.
    """
    if limits_are_as_strict(operators, flows):
        return operators
    if limits_are_as_strict(flows, operators):
        return flows
    return MassDelete(
        number=min((each.number for each in (flows, operators) if each.number is not None), default=None),
        percent=min((each.percent for each in (flows, operators) if each.percent is not None), default=None),
        when="both" if flows.needs_both and operators.needs_both else "either",
        least=min(flows.least, operators.least),
    )
