"""Routing a record to its slice: a dataset's partition scheme and what it gives (#49, `fcon_core`).

A scheme is plain data: its fields in order, each a plain value of a record's field, the `day`
or `month` of a time field in the scheme's time zone, or a `bucket` of the key's SHA-256, never
Python's `hash()`, which changes between runs. From it come a record's slice values, their one
canonical spelling, the slice's start and end in UTC (through `zoneinfo`, so a daylight-saving
day is 23 or 25 hours) and its business name, made each time it is shown. Pure rules: the
server's reading and the in-memory engine both call them; the server keeps the slice's row.
"""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal, cast
from zoneinfo import ZoneInfo

from fcon_sdk.values import Partition

type Kind = Literal["value", "day", "month", "bucket"]


type Values = dict[str, Any]


ALL = "All"  # the one slice of a dataset with no scheme, and a split dataset's whole slice


_JOIN = " · "


@dataclass(frozen=True)
class Field:
    """One field of a scheme: the slice value's `name`, its `kind`, the record's field it is taken from.

    A `bucket` takes no record field: it is the key's SHA-256 modulo `buckets`.
    """

    name: str
    kind: Kind
    source: str = ""
    buckets: int = 0


@dataclass(frozen=True)
class Scheme:
    """How a dataset is split: its fields in order, and the time zone its days and months are in."""

    fields: tuple[Field, ...] = ()
    time_zone: str = "UTC"


def _local_time(value: object, zone: ZoneInfo) -> datetime:
    """A record's time as a time in `zone`; a time without an offset is taken to be in `zone`."""
    moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=zone)
    return moment.astimezone(zone)


def _bucket(key: str, buckets: int) -> int:
    """The key's bucket: the first 8 bytes of its SHA-256, modulo the count, the same on every run."""
    return int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big") % buckets


def slice_values(scheme: Scheme, record: Mapping[str, object], key: str) -> Values:
    """The values of the slice `record` belongs to, by field name; `{}` for a dataset with no scheme.

    Raises `ValueError` when the record lacks a field the scheme takes its values from.
    """
    zone = ZoneInfo(scheme.time_zone)
    values: Values = {}
    for field in scheme.fields:
        if field.kind == "bucket":
            values[field.name] = _bucket(key, field.buckets)
            continue
        if field.source not in record:
            raise ValueError(f"the record has no {field.source}, which the slice's {field.name} comes from")
        value = record[field.source]
        if field.kind == "day":
            value = _local_time(value, zone).date().isoformat()
        elif field.kind == "month":
            value = f"{_local_time(value, zone):%Y-%m}"
        values[field.name] = value
    return values


class SliceNeedsRecordError(ValueError):
    """A key alone can't say its slice: the dataset is split by a record's field, not only the key's hash."""


def slice_of(scheme: Scheme, key: str, record: Mapping[str, object] | None = None) -> Values:
    """The values of the slice the record of `key` belongs to: the one way to sort a record (#208, #207).

    With the record, its own values decide. Without it, the key decides only when the scheme has no
    fields or only `bucket` fields; otherwise `SliceNeedsRecordError` says the record is needed.
    """
    if record is not None:
        return slice_values(scheme, record, key)
    by_field = [field.name for field in scheme.fields if field.kind != "bucket"]
    if by_field:
        raise SliceNeedsRecordError(f"the record is needed to know the slice of a split by {', '.join(by_field)}")
    return slice_values(scheme, {}, key)


# Kept, not made per call as `json.dumps` with options does: reading spells every record's values.
_ENCODER = json.JSONEncoder(sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def values_key(values: Mapping[str, object]) -> str:
    """The values' one canonical spelling: JSON, keys sorted, no spaces."""
    return _ENCODER.encode(values)


def _next_month(month: date) -> date:
    """The first day of the month after `month`'s."""
    return date(month.year + month.month // 12, month.month % 12 + 1, 1)


def _utc_midnight(day: date, zone: ZoneInfo) -> datetime:
    """The instant `day` starts in `zone`, in UTC."""
    return datetime(day.year, day.month, day.day, tzinfo=zone).astimezone(UTC)


def slice_bounds(scheme: Scheme, values: Mapping[str, object]) -> tuple[datetime | None, datetime | None]:
    """The slice's start and end in UTC, from its first day or month field; None and None without one.

    The dataset's whole slice, its values empty, spans every day: None and None too.
    """
    if not values:
        return None, None
    zone = ZoneInfo(scheme.time_zone)
    for field in scheme.fields:
        if field.kind == "day":
            day = date.fromisoformat(str(values[field.name]))
            return _utc_midnight(day, zone), _utc_midnight(day + timedelta(days=1), zone)
        if field.kind == "month":
            month = date.fromisoformat(f"{values[field.name]}-01")
            return _utc_midnight(month, zone), _utc_midnight(_next_month(month), zone)
    return None, None


def _part_name(field: Field, value: object) -> str:
    """One field's part of a business name: "Shop 12", "18 Oct 2026", "Oct 2026", "Bucket 7 of 32"."""
    match field.kind:
        case "day":
            day = date.fromisoformat(str(value))
            return f"{day.day} {day:%b %Y}"
        case "month":
            return f"{date.fromisoformat(f'{value}-01'):%b %Y}"
        case "bucket":
            return f"Bucket {value} of {field.buckets}"
        case _:  # a plain value
            return f"{field.name.replace('_', ' ').capitalize()} {value}"


LABEL_MOST = 200  # characters a slice's label may have: it is shown in a page's line, never searched (#209)


def checked_labels(scheme: Scheme, labels: object) -> dict[str, str]:
    """A slice's labels as a flow's `partition_labels` gave them: a text of at most `LABEL_MOST` characters per field.

    Raises `ValueError`, saying what to change, for labels that are no mapping, a name that is no
    field of the split, or a label that is no text or is too long. The package's code gives them,
    so the package host and the server both check them.
    """
    if not isinstance(labels, Mapping):
        raise ValueError(  # noqa: TRY004  # one error for every way labels are wrong: each caller refuses them alike
            f"the labels are {type(labels).__name__}, not a mapping of a field's name to its label"
        )
    fields = {field.name for field in scheme.fields}
    checked: dict[str, str] = {}
    for name, label in cast(Mapping[object, object], labels).items():
        if name not in fields:
            raise ValueError(f"{name!r} is no field of the split: label one of {', '.join(sorted(fields)) or 'none'}")
        if not isinstance(label, str) or len(label) > LABEL_MOST or "\x00" in label:
            raise ValueError(f"the label of {name} is not a text of at most {LABEL_MOST} characters, without NUL")
        checked[str(name)] = label
    return checked


def business_name(scheme: Scheme, values: Mapping[str, object], labels: Mapping[str, str] | None = None) -> str:
    """The slice's name as a person reads it, its fields' parts in order: "Shop 12 · 18 Oct 2026".

    A label from code for a field replaces that field's part; a dataset with no scheme, and a split
    dataset's whole slice (its values empty), have "All".
    """
    if not values:
        return ALL
    labels = labels or {}
    parts = [labels.get(field.name) or _part_name(field, values[field.name]) for field in scheme.fields]
    return _JOIN.join(parts) or ALL


def partition_of(scheme: Scheme, record: Mapping[str, object], key: str) -> Partition:
    """The partition a record belongs to: its slice values and the slice's UTC range.

    Raises `ValueError` when the record lacks a field the scheme takes its values from.
    """
    values = slice_values(scheme, record, key)
    starts_at, ends_at = slice_bounds(scheme, values)
    return Partition(values, starts_at, ends_at)
