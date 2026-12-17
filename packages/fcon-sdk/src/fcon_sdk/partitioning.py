"""How a dataset is split into slices: `ByDay`, `ByMonth`, `ByValue` and `ByKeyHash` (#49 point 2; #31 point 3).

Each is plain data and compiles to one field of the shared core's scheme (`fcon_sdk.core.
partitions`), so the hub routes each record to its slice from its own values. Several split a
dataset together, in order (`(ByValue("shop"), ByDay("created_at"))`); their days and months are
in one time zone. A pushed dataset (`Events()`) is split by a hash of its key only, four buckets
by default (#31 round 1).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fcon_sdk.core.partitions import Field, Scheme
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.values import is_count

PUSHED_BUCKETS = 4  # a pushed dataset's buckets by default (#31 round 1, "fewer event versions")


def checked_zone(where: str, time_zone: str) -> str:
    """The time zone's name, when the time zone database has it; refused with `FlowCodeError` naming `where` otherwise."""
    try:
        ZoneInfo(time_zone)
    except ZoneInfoNotFoundError, ValueError:
        raise FlowCodeError(
            "unknown-time-zone",
            where,
            f"{time_zone!r} is not a time zone",
            'Name one as the time zone database spells it, such as "UTC" or "Europe/Paris".',
        ) from None
    return time_zone


@dataclass(frozen=True)
class ByDay:
    """Slices by the day of a time field, in `time_zone`."""

    field: str
    time_zone: str = "UTC"

    def __post_init__(self) -> None:
        checked_zone(f"ByDay({self.field!r})", self.time_zone)

    def scheme_field(self) -> Field:
        """The shared core's field for it."""
        return Field("day", "day", self.field)


@dataclass(frozen=True)
class ByMonth:
    """Slices by the month of a time field, in `time_zone`."""

    field: str
    time_zone: str = "UTC"

    def __post_init__(self) -> None:
        checked_zone(f"ByMonth({self.field!r})", self.time_zone)

    def scheme_field(self) -> Field:
        """The shared core's field for it."""
        return Field("month", "month", self.field)


@dataclass(frozen=True)
class ByValue:
    """Slices by the plain value of a field, such as a shop's number."""

    field: str

    def scheme_field(self) -> Field:
        """The shared core's field for it."""
        return Field(self.field, "value", self.field)


@dataclass(frozen=True)
class ByKeyHash:
    """Slices by a hash of the record's key into `buckets`, the same on every run."""

    buckets: int = PUSHED_BUCKETS

    def __post_init__(self) -> None:
        if not is_count(self.buckets, least=1):
            raise FlowCodeError(
                "bad-buckets",
                "ByKeyHash",
                f"{self.buckets!r} is not a count of buckets",
                "Give a whole number from 1 up.",
            )

    def scheme_field(self) -> Field:
        """The shared core's field for it."""
        return Field("bucket", "bucket", buckets=self.buckets)


type Split = ByDay | ByMonth | ByValue | ByKeyHash


def splits_of(where: str, partition: object) -> tuple[Split, ...]:
    """The dataset's splits in order, from one split, a tuple or list of them, or None.

    Raises `FlowCodeError` for something that is not a split, or one field split twice.
    """
    given: Sequence[object] = (
        ()
        if partition is None
        else cast(Sequence[object], partition)
        if isinstance(partition, tuple | list)
        else (partition,)
    )
    splits: list[Split] = []
    for each in given:
        if not isinstance(each, ByDay | ByMonth | ByValue | ByKeyHash):
            raise FlowCodeError(
                "not-a-partition",
                where,
                f"partition is given {each!r}",
                "Split by ByDay(field), ByMonth(field), ByValue(field) or ByKeyHash(), or a tuple of them.",
            )
        splits.append(each)
    names = [each.scheme_field().name for each in splits]
    if len(set(names)) != len(names):
        raise FlowCodeError("partition-twice", where, "a slice field is split twice", "Split by each field once.")
    return tuple(splits)


def scheme_of(where: str, splits: Sequence[Split]) -> Scheme:
    """The shared core's scheme of the splits: their fields in order, in their one time zone.

    Raises `FlowCodeError` when two splits use different time zones.
    """
    zones = {each.time_zone for each in splits if isinstance(each, ByDay | ByMonth)}
    if len(zones) > 1:
        raise FlowCodeError(
            "two-time-zones", where, f"the days and months are in {len(zones)} time zones", "Use one time zone for all."
        )
    return Scheme(tuple(each.scheme_field() for each in splits), zones.pop() if zones else "UTC")
