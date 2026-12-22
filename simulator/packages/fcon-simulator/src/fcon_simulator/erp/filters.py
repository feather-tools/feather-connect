"""ERP 1's `$filter` and `$orderby`: which entities a list read takes, and in what order (issue 124, design decision 10).

A filter is comparisons (`eq`, `gt`, `ge`, `lt`, `le`) joined by `and`, each a field and a literal:
`'text'` (a quote in it doubled) for a text or a number field, a whole number bare or quoted for
a whole-number field (SAP's day count, `NumberOfDaysSinceLastChange ge 0`), `datetimeoffset'<ISO>'` or `datetime'<ISO>'`
for a date field (compared by its day) or the change time (compared to the millisecond, as the ERP
shows it, so a program paging by change time and key misses no entity). An order is a comma list
of fields, each optionally `asc`. odata.py parses the options with these and turns a FilterError
into the ERP's 400; iflows.py applies them to the entities it reads. Holds no state.
"""

import operator
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Literal

type ValueKind = Literal["text", "integer", "decimal", "date", "time"]  # a field's kind, "time" the change time
type Comparable = str | Decimal | date | datetime
type SortKey = tuple[tuple[bool, Comparable], ...]

COMPARISON = re.compile(  # a field, an operator, and a literal: quoted, a time, or anything up to a space
    r"\s*(?P<field>[A-Za-z_][A-Za-z0-9_]*)\s+(?P<operator>\S+)\s+"
    r"(?P<literal>(?:datetimeoffset|datetime)?'(?:[^']|'')*'|\S+)\s*"
)
AND = re.compile(r"and\s+")
QUOTED = re.compile(r"'((?:[^']|'')*)'")
WHOLE_NUMBER = re.compile(r"-?[0-9]{1,9}")  # a whole number written bare
TIME = re.compile(r"(?:datetimeoffset|datetime)'([^']*)'")
ORDER_PART = re.compile(r"(?P<field>[A-Za-z_][A-Za-z0-9_]*)(?:\s+asc)?")
OPERATORS: dict[str, Callable[[Comparable, Comparable], bool]] = {
    "eq": operator.eq,
    "gt": operator.gt,
    "ge": operator.ge,
    "lt": operator.lt,
    "le": operator.le,
}
GRAMMAR = "The filter must be comparisons joined by and, such as Product gt 'FG-1001', not {rest!r}."


class FilterError(ValueError):
    """A `$filter` or `$orderby` ERP 1 does not take, saying what is wrong."""


@dataclass(frozen=True)
class Comparison:
    """One comparison of a filter: an entity's field, compared by `operator` with `value` (already of the field's kind)."""

    field: str
    operator: str
    kind: ValueKind
    value: Comparable

    def holds(self, values: Mapping[str, object]) -> bool:
        """Whether the entity whose fields are `values` passes; one without the field does not."""
        actual = values.get(self.field)
        if actual is None:
            return False
        return OPERATORS[self.operator](comparable(self.kind, actual), self.value)


def to_the_millisecond(moment: datetime) -> datetime:
    """`moment` without what is finer than a millisecond: the ERP shows change times to the millisecond."""
    return moment.replace(microsecond=moment.microsecond // 1000 * 1000)


def comparable(kind: ValueKind, value: object) -> Comparable:
    """A field's value in the form a filter and an order compare: numbers as decimals, the change time to the millisecond."""
    if kind == "time" and isinstance(value, datetime):
        return to_the_millisecond(value)
    if kind in ("integer", "decimal"):
        return Decimal(str(value))
    if kind == "date":
        return date.fromisoformat(str(value))
    return str(value)


def parse_filter(text: str, kinds: Mapping[str, ValueKind], label: str) -> tuple[Comparison, ...]:
    """The comparisons of `text`, each on one of `kinds`' fields (`label` names the entities); else a FilterError."""
    comparisons: list[Comparison] = []
    rest = text.strip()
    while True:
        found = COMPARISON.match(rest)
        if found is None:
            raise FilterError(GRAMMAR.format(rest=rest))
        comparisons.append(_comparison(found, kinds, label))
        rest = rest[found.end() :]
        if not rest:
            return tuple(comparisons)
        joined = AND.match(rest)
        if joined is None:
            raise FilterError(GRAMMAR.format(rest=rest))
        rest = rest[joined.end() :]


def _comparison(found: re.Match[str], kinds: Mapping[str, ValueKind], label: str) -> Comparison:
    """The comparison one match of COMPARISON names, its field known and its literal of the field's kind."""
    field, operator_name, literal = found.group("field", "operator", "literal")
    if field not in kinds:
        raise FilterError(f"{label} have no field {field!r} to filter on.")
    if operator_name not in OPERATORS:
        raise FilterError(f"The filter's comparisons are eq, gt, ge, lt and le, not {operator_name!r}.")
    kind = kinds[field]
    return Comparison(field, operator_name, kind, _literal(field, kind, literal))


def _literal(field: str, kind: ValueKind, literal: str) -> Comparable:
    """The value a literal gives a comparison on `field`, of the field's kind; a FilterError when it is not one."""
    if kind in ("date", "time"):
        moment = _time(field, literal)
        return moment.date() if kind == "date" else to_the_millisecond(moment)
    quoted = QUOTED.fullmatch(literal)
    if kind == "text":
        if quoted is None:
            raise FilterError(f"{field} is compared with a quoted text, such as 'FG-1001', not {literal!r}.")
        return quoted.group(1).replace("''", "'")
    bare = kind == "integer" and WHOLE_NUMBER.fullmatch(literal) is not None  # Edm.Int32 is written bare
    number = _number(literal) if bare else None if quoted is None else _number(quoted.group(1))
    if number is None:
        raise FilterError(f"{field} is compared with a number in quotes, such as '349.00', not {literal!r}.")
    return number


def _number(text: str) -> Decimal | None:
    """The finite number `text` holds, or None when it holds none."""
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _time(field: str, literal: str) -> datetime:
    """The time a `datetimeoffset'...'` or `datetime'...'` literal names, in UTC (UTC when it names no zone)."""
    found = TIME.fullmatch(literal)
    if found is None:
        raise FilterError(
            f"{field} is compared with a time, such as datetimeoffset'2027-01-31T08:00:00Z', not {literal!r}."
        )
    try:
        moment = datetime.fromisoformat(found.group(1))
    except ValueError:
        raise FilterError(f"{found.group(1)!r} is not a time such as 2027-01-31T08:00:00Z.") from None
    return moment.astimezone(UTC) if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def passes(comparisons: tuple[Comparison, ...], values: Mapping[str, object]) -> bool:
    """Whether the entity whose fields are `values` passes every comparison (an empty filter passes all)."""
    return all(comparison.holds(values) for comparison in comparisons)


def parse_order(text: str, kinds: Mapping[str, ValueKind], label: str) -> tuple[str, ...]:
    """The fields `$orderby` names, in order, each one of `kinds`' fields and ascending; else a FilterError."""
    order: list[str] = []
    for part in (part.strip() for part in text.split(",")):
        found = ORDER_PART.fullmatch(part)
        if found is None:
            raise FilterError(
                f"$orderby takes fields in ascending order, such as LastChangeDateTime,Product, not {part!r}."
            )
        if found.group("field") not in kinds:
            raise FilterError(f"{label} have no field {found.group('field')!r} to order by.")
        order.append(found.group("field"))
    return tuple(order)


def sort_key(order: tuple[str, ...], kinds: Mapping[str, ValueKind]) -> Callable[[Mapping[str, object]], SortKey]:
    """What an entity whose fields are `values` sorts by in `order`: one without a field before those with it."""

    def key(values: Mapping[str, object]) -> SortKey:
        """The entity's sort key, field by field."""
        parts: list[tuple[bool, Comparable]] = []
        for field in order:
            value = values.get(field)
            parts.append((False, "") if value is None else (True, comparable(kinds[field], value)))
        return tuple(parts)

    return key
