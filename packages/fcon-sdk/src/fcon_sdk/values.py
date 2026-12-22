"""The small values of the contract: positions, partitions, deleted keys and `Skip` (#49 round 4).

A position (where a read got to) and a partition (a slice's typed values plus its UTC range, as
#31 point 3 keeps it) are JSON values of at most `LARGEST_JSON` bytes in their canonical
spelling, so the hub can store them beside a version. `Deleted(key)` is a source saying a record
is gone; `Skip` is what a transform returns to leave a record out.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import cast

from fcon_sdk.core.fingerprints import canonical_json
from fcon_sdk.errors import FlowCodeError

LARGEST_JSON = 16_384  # bytes: the size cap of a position or a partition, set in this build (#49 round 1)

type JsonValue = None | bool | int | float | str | list[JsonValue] | dict[str, JsonValue]
type Position = JsonValue
"""Where a read got to: the connector's own JSON value (a stamp and a key, a page token...).

The hub starts the next read the dataset's look-back earlier when it is a time or a day (ISO 8601),
or an object whose `at` is one.
"""


def _is_plain_json(value: object) -> bool:
    """Whether `value` is JSON as it is: texts, numbers, booleans, null, lists and objects with text keys."""
    match value:
        case None | bool() | int() | float() | str():
            return True
        case list():
            return all(_is_plain_json(each) for each in cast(list[object], value))
        case dict():
            items = cast(dict[object, object], value).items()
            return all(isinstance(key, str) and _is_plain_json(each) for key, each in items)
        case _:
            return False


def checked_json(value: object, what: str) -> JsonValue:
    """`value` when it is plain JSON of at most `LARGEST_JSON` bytes; `what` names it in the error.

    Raises `FlowCodeError` for a value JSON cannot hold as it is (a date, a set) or one too large.
    """
    if not _is_plain_json(value):
        raise FlowCodeError(
            "not-json", what, f"{what} is not plain JSON", "Give texts, numbers, true, false, null, lists and objects."
        )
    size = len(canonical_json(value).encode())
    if size > LARGEST_JSON:
        raise FlowCodeError(
            "json-too-large",
            what,
            f"{what} is {size} bytes of JSON, more than {LARGEST_JSON}",
            "Keep only what is needed to resume or to name the slice, such as a time and a key.",
        )
    return cast(JsonValue, value)


def is_count(value: object, least: int) -> bool:
    """Whether `value` is a whole number (not a boolean) of at least `least`."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


@dataclass(frozen=True)
class Partition:
    """A slice of a dataset: its typed values by field, and its start and end in UTC when it has a time field."""

    values: dict[str, JsonValue]
    starts_at: datetime | None = None
    ends_at: datetime | None = None

    def __post_init__(self) -> None:
        checked_json(self.values, "a partition's values")


@dataclass(frozen=True)
class Deleted:
    """A source saying the record with this key is gone, or, from `fetch`, was not found."""

    key: str


class SkipType(Enum):
    """The type of `Skip`: one value only."""

    SKIP = "skip"

    def __repr__(self) -> str:
        return "Skip"


Skip = SkipType.SKIP
"""What a transform returns to leave a record out; at a route, a record sent before stays at the destination."""


@dataclass(frozen=True)
class Delete:
    """What a route transform returns to delete the record at the destination: every piece it was sent as.

    A route's `Skip` never deletes; `Delete()` is the explicit signal, for example
    `if record["discontinued"]: return fc.Delete()`.
    """
