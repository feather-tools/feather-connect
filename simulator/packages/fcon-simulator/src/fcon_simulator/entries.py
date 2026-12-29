"""Entries, the records a simulated system holds, and their kinds (design decision 2, tasks 3.1).

An `EntryKind` names a kind of entry (items, prices), its key field and its fields; each `Field`
checks a value at the edge and keeps it in one canonical form that is also its JSON: text and
dates (ISO 8601) as strings, decimals as strings with fixed places ("25.00"), whole numbers as
ints. A value that cannot be kept is a `Refusal`, which says what is wrong. Holds no state.
"""

import dataclasses
import random
import re
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Literal

type Value = str | int
type Entry = dict[str, Value]
type FieldKind = Literal["text", "integer", "decimal", "date"]
type Maker = Callable[[random.Random, int], Mapping[str, object]]
type SeeingMaker = Callable[[random.Random, int, Making], Mapping[str, object]]  # a maker that sees its system
type Filler = Callable[[Mapping[str, object]], Mapping[str, object]]  # an old saved entry's missing values

MAX_TEXT = 200  # characters in a text value: a simulated system's fields are short
MAX_DIGITS = 18  # digits in a whole number, so it fits the 64-bit integers outside systems use
WHOLE_NUMBER = re.compile(rf"-?[0-9]{{1,{MAX_DIGITS}}}")  # ASCII digits, one leading minus at most
DOT_SEGMENTS = frozenset({".", ".."})  # keys a browser resolves away in an address, so never kept
MADE_DATES_FROM = date(2027, 1, 1)  # made dates start here, not today, so a run repeats (R13.9)


def whole_number(value: object) -> int | None:
    """The whole number `value` holds (a JSON number, or text such as "-12"), or None when it holds none.

    Strict, so nothing a person or a program sends makes `int()` fail: ASCII digits only, one
    leading minus at most, at most MAX_DIGITS digits. Whether a minus is allowed is the caller's.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if abs(value) < 10**MAX_DIGITS else None
    if isinstance(value, str) and WHOLE_NUMBER.fullmatch(value.strip()):
        return int(value)
    return None


class Refusal(ValueError):
    """A request the simulator refuses, saying what is wrong; `status` is its HTTP status.

    `field` names the value the problem is about, when it is about one (`price`, `adds`), so the
    control page can tie its alert to that field.
    """

    status = 422

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.field = field


class NotFound(Refusal):
    """A request for an entry, a kind, a scenario or a system that is not there."""

    status = 404


class AlreadyThere(Refusal):
    """A new entry whose key another entry of its kind already has."""

    status = 409


@dataclass(frozen=True)
class Making:
    """What a maker may see of its system as it makes an entry: today on its clock, the keys and entries held per kind.

    `entries` holds each kind's entries sorted by key, for a maker that must read their fields
    (a line's bill); empty when the maker is called with no system.
    """

    today: date
    held: Mapping[str, tuple[str, ...]]
    entries: Mapping[str, tuple[Entry, ...]] = dataclasses.field(default_factory=dict[str, tuple[Entry, ...]])


@dataclass(frozen=True)
class Field:
    """One field of a kind of entry: its name in JSON, its label on the page, and what it holds.

    An `optional` text field may be empty, and an entry given without it has it empty.
    """

    name: str
    label: str
    kind: FieldKind = "text"
    places: int = 2  # a decimal's places
    optional: bool = False

    def parse(self, value: object) -> Value:
        """The value in its canonical form, or a Refusal saying why it cannot be kept."""
        parsers: dict[FieldKind, Callable[[object], Value]] = {
            "text": self._text,
            "integer": self._integer,
            "decimal": self._decimal,
            "date": self._date,
        }
        return parsers[self.kind](value)

    def _text(self, value: object) -> str:
        """Text without the spaces around it, neither empty nor too long."""
        if not isinstance(value, str):
            raise Refusal(f"{self.label} must be text.", self.name)
        text = value.strip()
        if not text and not self.optional:
            raise Refusal(f"{self.label} must not be empty.", self.name)
        if len(text) > MAX_TEXT:
            raise Refusal(f"{self.label} must be at most {MAX_TEXT} characters.", self.name)
        return text

    def _integer(self, value: object) -> int:
        """A whole number, from a JSON number or a form's text."""
        number = whole_number(value)
        if number is None:
            raise Refusal(f"{self.label} must be a whole number, not {value!r}.", self.name)
        return number

    def _decimal(self, value: object) -> str:
        """A decimal rounded to the field's places, as text ("25.00")."""
        try:
            number = Decimal(value if isinstance(value, str) else repr(value))
        except InvalidOperation:
            number = Decimal("NaN")
        if isinstance(value, bool) or not number.is_finite():
            raise Refusal(f"{self.label} must be a number, not {value!r}.", self.name)
        try:
            return str(number.quantize(Decimal(1).scaleb(-self.places), rounding=ROUND_HALF_UP))
        except InvalidOperation:  # more digits than a decimal holds at the field's places
            raise Refusal(f"{self.label} must be a smaller number, not {value!r}.", self.name) from None

    def _date(self, value: object) -> str:
        """A date as ISO 8601 text ("2027-01-31")."""
        try:
            return date.fromisoformat(str(value) if isinstance(value, str) else "").isoformat()
        except ValueError:
            raise Refusal(f"{self.label} must be a date such as 2027-01-31, not {value!r}.", self.name) from None

    def made(self, rng: random.Random, number: int) -> Value:
        """A value for a new entry made in automatic mode: the `number`th made, from `rng`."""
        if self.kind == "integer":
            return rng.randint(0, 1000)
        if self.kind == "decimal":
            return self.parse(str(Decimal(rng.randint(100, 100_000)) / 100))
        if self.kind == "date":
            return (MADE_DATES_FROM + timedelta(days=rng.randint(0, 365))).isoformat()
        return f"{self.label} {number}"


@dataclass(frozen=True)
class EntryKind:
    """A kind of entry a simulated system serves or receives: its fields, its key, how new ones are made.

    `maker(rng, number)` makes the `number`th new entry for automatic mode from the system's seeded
    random numbers; a `seeing_maker(rng, number, making)`, declared in its place, also sees its
    system as a `Making`: today and the keys held (a price for a product held, valid from today,
    issue 132). Without either, each field makes its own value, and the key is made by its type:
    `<name>-<number>` for text, the next number after those taken for a whole number, else the
    value its field makes.

    `saved_before(values)` gives the values of the fields added to the kind after a state file
    saved the entry `values` holds, so a file saved before them still loads; None when the kind
    has always had every field.
    """

    name: str
    label: str
    key: str
    fields: tuple[Field, ...]
    maker: Maker | None = None
    seeing_maker: SeeingMaker | None = None
    saved_before: Filler | None = None

    def __post_init__(self) -> None:
        """Refuse a kind whose key is not one of its fields, or with two makers: a mistake in the system."""
        if self.key not in {field.name for field in self.fields}:
            raise ValueError(f"The kind {self.name!r}: its key {self.key!r} is not among its fields.")
        if self.maker is not None and self.seeing_maker is not None:
            raise ValueError(f"The kind {self.name!r} has one maker: a maker or a seeing maker, not both.")

    def field(self, name: str) -> Field:
        """The field called `name`, or a Refusal naming the kind's fields."""
        for field in self.fields:
            if field.name == name:
                return field
        names = ", ".join(field.name for field in self.fields)
        raise Refusal(f"{self.label} have no field {name!r}: their fields are {names}.")

    def sorted_keys(self, keys: Iterable[str]) -> list[str]:
        """`keys` (as held, in text) in the order of their field's type: 9 before 10 for numbers."""
        key_kind = self.field(self.key).kind
        if key_kind == "integer":
            return sorted(keys, key=int)
        if key_kind == "decimal":
            return sorted(keys, key=Decimal)
        return sorted(keys)  # text, and dates in ISO 8601, sort as text

    def parse(self, values: Mapping[str, object], *, partial: bool = False) -> Entry:
        """The entry `values` give, checked field by field; with `partial`, only the fields given.

        A key of "." or ".." is refused: in an entry's address a browser resolves it away.
        """
        entry = {name: self.field(name).parse(value) for name, value in values.items()}
        if not partial:
            entry |= {field.name: "" for field in self.fields if field.optional and field.name not in entry}
        if str(entry.get(self.key)) in DOT_SEGMENTS:
            raise Refusal(f"{self.field(self.key).label} cannot be '.' or '..'.", self.key)
        missing = [field.name for field in self.fields if field.name not in entry]
        if missing and not partial:
            raise Refusal(f"{self.label} need every field; missing: {', '.join(missing)}.", missing[0])
        return entry

    def make(self, rng: random.Random, number: int, taken: Collection[str] = (), making: Making | None = None) -> Entry:
        """A new entry for automatic mode, the `number`th made, from the system's random numbers.

        `taken` are the keys the kind holds, for a whole-number key to be made past them. `making`
        is what a seeing maker sees of the system; without it, a seeing maker sees MADE_DATES_FROM
        as today, `taken` as this kind's keys and no key of any other kind.

        A maker that cannot make an entry now (for want of another kind's entries) raises Refusal,
        and so does this. An entry a maker makes that the kind does not take is a mistake in its
        system's module: a ValueError that is not a Refusal, so automatic mode does not skip it.
        """
        if self.seeing_maker is not None:
            return self._checked(self.seeing_maker(rng, number, making or self._alone(taken)))
        if self.maker is not None:
            return self._checked(self.maker(rng, number))
        entry = {field.name: field.made(rng, number) for field in self.fields}
        key_kind = self.field(self.key).kind
        if key_kind == "text":
            entry[self.key] = f"{self.name}-{number:05d}"
        elif key_kind == "integer":
            entry[self.key] = max((int(key) for key in taken), default=0) + 1
        return entry

    def _checked(self, made: Mapping[str, object]) -> Entry:
        """The entry a maker `made`, checked; a ValueError, not a Refusal, when the kind does not take it."""
        try:
            return self.parse(made)
        except Refusal as refusal:
            raise ValueError(str(refusal)) from None

    def _alone(self, taken: Collection[str]) -> Making:
        """What a seeing maker sees with no system: MADE_DATES_FROM as today, `taken` as this kind's keys, none of others."""
        held: defaultdict[str, tuple[str, ...]] = defaultdict(tuple, {self.name: tuple(taken)})
        return Making(MADE_DATES_FROM, held)
