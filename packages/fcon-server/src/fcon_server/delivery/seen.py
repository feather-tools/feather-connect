"""One change as a person looks at it: what the source has, what would be or was sent, what the destination has (approvals).

`seen` puts the three side by side for one who may see personal data, the fields the route's `review`
names first, then those that differ; `hidden` leaves the key and the rule for one who may not, so no
page can show a value by mistake: there is none in what it is given. The same for a change that waits
and for one already sent.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from fractions import Fraction

from fcon_sdk.core.gate import is_same, number_in
from fcon_sdk.core.gate_approved import CHANGED_SINCE
from fcon_sdk.review import Review
from fcon_server.delivery.kept import ChangeKind, KeptChange, KnownFrom


class Missing(Enum):
    """What stands where there is no record, or no field: none is there, or what is there can't be told."""

    NOT_THERE = "not there"
    NOT_KNOWN = "not known"
    TOO_MUCH = "too much to read"


type Side = Mapping[str, object] | Missing
"""A record's fields on one side, or why there are none."""


@dataclass(frozen=True)
class SeenField:
    """A field on the three sides: its value, or `Missing`; whether what is sent differs from what is there now.

    `matters` marks one the route's review names; `move` is the share a number moved by, 1 being 100%.
    """

    name: str
    source: object = field(repr=False)
    sent: object = field(repr=False)
    now: object = field(repr=False)
    is_changed: bool
    matters: bool
    move: Fraction | None = field(repr=False)


@dataclass(frozen=True)
class SeenChange:
    """A change as this person may see it.

    `why` holds the values that matched, or for one who may not see them (`is_hidden`) the rule's own
    text; `known_from` says how what the destination has is known, None when hidden. `source_is` says
    why the source's record isn't shown, None when it is. `is_changed_since` marks one whose value at
    the destination moved after its approval, so that it waits again. `behind` later changes of the
    record wait behind it.
    """

    key: str
    kind: ChangeKind | None
    rule: str | None
    why: str | None = field(repr=False)
    title: str | None = field(repr=False)
    fields: tuple[SeenField, ...] = field(repr=False)
    known_from: KnownFrom | None
    source_is: Missing | None
    is_changed_since: bool
    behind: int
    is_hidden: bool = False


def hidden(change: KeptChange, behind: int) -> SeenChange:
    """The change for one who may not see personal data: its key, what it does, and which rule holds it."""
    is_again = change.line == CHANGED_SINCE
    return SeenChange(change.key, change.kind, change.rule, change.line, None, (), None, None, is_again, behind, True)


def seen(change: KeptChange, source: Side, review: Review | None, behind: int) -> SeenChange:
    """The change for one who may see personal data, beside its source's record."""
    sent = Missing.NOT_THERE if change.record is None else change.record
    return SeenChange(
        change.key,
        change.kind,
        change.rule,
        change.why,
        _title(change, review),
        _fields(source, sent, _now(change), () if review is None else tuple(review.fields)),
        change.known_from,
        source if isinstance(source, Missing) else None,
        change.line == CHANGED_SINCE,
        behind,
    )


def biggest_move(change: KeptChange, review: Review | None) -> Fraction:
    """How big the change is, to put the biggest first: the largest share a field moved by, 0 for none that did.

    Of the fields the review says matter most, or of every field when it names none.
    """
    now, sent = change.current or {}, change.record or {}
    names = review.fields if review is not None and review.fields else sent
    moves = (_move(now.get(name), sent.get(name)) for name in names)
    return max((abs(move) for move in moves if move is not None), default=Fraction(0))


def _now(change: KeptChange) -> Side:
    """What the destination has, as far as it is known."""
    if change.current is not None:
        return change.current
    return Missing.NOT_KNOWN if change.known_from == "not known" else Missing.NOT_THERE


def _title(change: KeptChange, review: Review | None) -> str | None:
    """What the review titles the record by, from what is sent, else from what is there; None for nothing to title it by."""
    if review is None or review.title is None:
        return None
    value = {**(change.current or {}), **(change.record or {})}.get(review.title)
    return None if value is None or value == "" else str(value)


def _of(side: Side, name: str) -> object:
    """The side's value of the field, or `Missing`."""
    return side if isinstance(side, Missing) else side.get(name, Missing.NOT_THERE)


def _fields(source: Side, sent: Side, now: Side, first: tuple[str, ...]) -> tuple[SeenField, ...]:
    """Every field of the three sides: those of `first`, then those that differ, those the destination has first, then the others."""
    sides = [side for side in (sent, source, now) if not isinstance(side, Missing)]
    fields = [
        SeenField(
            name,
            _of(source, name),
            _of(sent, name),
            _of(now, name),
            _differs(sent, now, name),
            name in first,
            _move(_of(now, name), _of(sent, name)),
        )
        for name in dict.fromkeys(name for side in sides for name in side)
    ]
    place = {name: at for at, name in enumerate(first)}
    return tuple(sorted(fields, key=lambda each: (place.get(each.name, len(place)), _rank(each))))


def _rank(each: SeenField) -> int:
    """Where a field that is not named comes: one that moves from one value to another, one only sent, the rest."""
    if not each.is_changed:
        return 2
    return 1 if isinstance(each.now, Missing) else 0


def _differs(sent: Side, now: Side, name: str) -> bool:
    """Whether the field is sent with another value than the destination has; not told where either record is missing."""
    if isinstance(sent, Missing) or isinstance(now, Missing) or name not in sent:
        return False
    return name not in now or not is_same(now[name], sent[name])


def _move(earlier: object, value: object) -> Fraction | None:
    """The share a number moved by, signed, 1 being 100%; None when either is no number, or it moved from 0 or not at all."""
    old, new = number_in(earlier), number_in(value)
    if old is None or new is None or not old or old == new:
        return None
    return Fraction(new - old) / abs(Fraction(old))
