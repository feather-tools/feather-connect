"""One change as a page prints it, kept or sent: the line it is told in, and what it opens to (approvals).

`change_line` takes what `fcon_server.delivery.seen` gives, which holds no value for a person who may
not see personal data, and makes the texts; `_change_line.html` prints them. A hold's page and the
page of a delivery already made show a change the same way.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction

from fcon_sdk.core.gate import value_text
from fcon_server.data.snapshot import MOST_BLOCKS
from fcon_server.delivery.kept import KnownFrom
from fcon_server.delivery.seen import Missing, SeenChange, SeenField

FIELDS_IN_LINE = 3
LONGEST_IN_LINE = 60
LONGEST_SHOWN = 2_000  # characters of one value in a change's table
NO_VALUE = "–"
_BADGES = {"new": "level-info", "update": "state-running", "delete": "state-failed"}
_NOT_KEPT = "The source's record is no longer kept."
_TOO_MUCH = (
    f"The source's record isn't shown: it is among more than {MOST_BLOCKS} blocks of stored records, too many to look"
    " through here."
)
WAITS_AGAIN = "The value at the destination changed after this was approved, so it waits again."


@dataclass(frozen=True)
class Badge:
    """A word that stands out, and how it is styled."""

    text: str
    style: str


@dataclass(frozen=True)
class _Words:
    """What a change is told in: the headings of its table's sides, and its notes."""

    source: str
    sent: str
    now: str
    known: Mapping[KnownFrom, str]
    no_source: str
    nothing_differs: str


_WOULD_BE_SENT = _Words(
    source="The source has",
    sent="Would be sent",
    now="There now",
    known={
        "destination": "What is there now was read from the destination.",
        "last sent": "What is there now is what this route sent last; it was not read.",
        "not known": "What is there now is not known.",
    },
    no_source="The source no longer has the record.",
    nothing_differs="nothing it sends differs from what is there now",
)
_WAS_SENT = _Words(
    source="The source had",
    sent="Was sent",
    now="There before",
    known={
        "last sent": "What was there before is what this route had sent last; the destination may have held something else.",
        "not known": "What was there before is not known.",
    },
    no_source="The source no longer had the record.",
    nothing_differs="nothing it sent differs from what was there before",
)


@dataclass(frozen=True)
class FieldLine:
    """A field's row: what the source has, what would be or was sent, and what the destination has."""

    name: str
    source: str = field(repr=False)
    sent: str = field(repr=False)
    now: str = field(repr=False)
    is_changed: bool
    matters: bool


@dataclass(frozen=True)
class ChangeLine:
    """A change's line, and what it opens to.

    `title` names the record: by the field the route's review says, with its `key` beside it, or by
    its key. `says` is what changes, in a few words, empty when it can't be told or shown. `why` is
    why it waits, None when nothing of its own holds it.
    """

    title: str = field(repr=False)
    key: str | None
    badge: Badge
    says: str = field(repr=False)
    why: str | None = field(repr=False)
    waits_again: str | None
    fields: tuple[FieldLine, ...] = field(repr=False)
    known: str | None
    source_note: str | None
    behind: str | None
    source_heading: str = _WOULD_BE_SENT.source
    sent_heading: str = _WOULD_BE_SENT.sent
    now_heading: str = _WOULD_BE_SENT.now


def change_line(change: SeenChange, *, is_sent: bool = False) -> ChangeLine:
    """The change's line, told as what would be sent, or as what was when `is_sent`."""
    words = _WAS_SENT if is_sent else _WOULD_BE_SENT
    kind = change.kind or "update"
    return ChangeLine(
        title=change.title or change.key,
        key=change.key if change.title else None,
        badge=Badge(kind, _BADGES[kind]),
        says=_says(change, words),
        why=None if change.is_changed_since else change.why,
        waits_again=WAITS_AGAIN if change.is_changed_since else None,
        fields=tuple(_field_line(each) for each in change.fields),
        known=_known(change, words),
        source_note=_source_note(change, words),
        behind=_behind(change.behind),
        source_heading=words.source,
        sent_heading=words.sent,
        now_heading=words.now,
    )


_NEW: Mapping[KnownFrom, str] = {
    "destination": "The destination was asked, and has no such record.",
    "last sent": "This route has sent no such record there; the destination was not asked.",
}


def _known(change: SeenChange, words: _Words) -> str | None:
    """How what is or was there is known; None for one who may not see it, and where a change sent put the record there first."""
    if change.known_from is None or (words is _WAS_SENT and change.kind == "new"):
        return None
    if change.kind == "new" and change.known_from in _NEW:
        return _NEW[change.known_from]
    return words.known[change.known_from]


def _source_note(change: SeenChange, words: _Words) -> str | None:
    """Why the source's record isn't shown; None when it is."""
    if change.source_is is None:
        return None
    says = {Missing.NOT_THERE: words.no_source, Missing.NOT_KNOWN: _NOT_KEPT, Missing.TOO_MUCH: _TOO_MUCH}
    return says[change.source_is]


def _behind(count: int) -> str | None:
    """How many later changes of the record wait behind it; None for none."""
    if not count:
        return None
    return f"{count} later change{'' if count == 1 else 's'} of it wait{'s' if count == 1 else ''} behind."


def _says(change: SeenChange, words: _Words) -> str:
    """What changes, in a few words: the fields that matter first, each with its value now and its new one."""
    if change.is_hidden:
        return ""
    if change.kind == "delete":
        return _joined(_told([(each, each.now) for each in change.fields]))
    if change.kind == "new" or change.known_from == "not known":
        return _joined(_told([(each, each.sent) for each in change.fields]))
    moved = [_moved(each) for each in change.fields if each.is_changed]
    return _joined(moved) if moved else words.nothing_differs


def _told(sides: Sequence[tuple[SeenField, object]]) -> list[str]:
    """The fields with a value on that side: only those that matter, where the review names any it has."""
    there = [(each, value) for each, value in sides if not isinstance(value, Missing)]
    matter = [(each, value) for each, value in there if each.matters]
    return [f"{each.name} {_short(value)}" for each, value in matter or there]


def _joined(said: Sequence[str]) -> str:
    """The first few of the fields told, and how many more there are."""
    more = len(said) - FIELDS_IN_LINE
    ends = [f"and {more} more field{'' if more == 1 else 's'}"] if more > 0 else []
    return "; ".join([*said[:FIELDS_IN_LINE], *ends])


def _moved(each: SeenField) -> str:
    """A field, its value now and its new one, and for a number how far it moved."""
    share = "" if each.move is None else f", {_percent(each.move)}"
    return f"{each.name} {_short(each.now)} → {_short(each.sent)}{share}"


def _percent(move: Fraction) -> str:
    """The share a number moved by, to a tenth of a percent: `+100%`, `-12.5%`."""
    sign = "+" if move > 0 else "-"
    tenths = round(abs(move) * 1000)
    if not tenths:
        return f"under {sign}0.1%"
    whole, tenth = divmod(tenths, 10)
    return f"{sign}{whole:,}{f'.{tenth}' if tenth else ''}%"


def _field_line(each: SeenField) -> FieldLine:
    """A field's row."""
    sides = (_shown(each.source), _shown(each.sent), _shown(each.now))
    return FieldLine(each.name, *sides, is_changed=each.is_changed, matters=each.matters)


def _text(value: object) -> str:
    """A value in plain words: a number in its own digits, a list or an object as JSON, a dash for none."""
    if isinstance(value, Missing):
        return NO_VALUE
    if isinstance(value, dict | list):
        return json.dumps(value, ensure_ascii=False, default=_plain)
    return value_text(value)


def _plain(value: object) -> str:
    """A value inside a list or an object that JSON has no spelling for, as text."""
    return f"{value:f}" if isinstance(value, Decimal) else str(value)


def _shown(value: object) -> str:
    """A value as the table shows it, one too long cut with its length."""
    text = _text(value)
    return text if len(text) <= LONGEST_SHOWN else f"{text[:LONGEST_SHOWN]}… ({len(text):,} characters)"


def _short(value: object) -> str:
    """A value as a line shows it, on one line and cut when long."""
    text = " ".join(_text(value).split())
    return text if len(text) <= LONGEST_IN_LINE else f"{text[:LONGEST_IN_LINE]}…"
