"""A connection's setting or secret as shown: its value in force or whether it is set, who changed it, its version (connection-secrets decisions 2 and 5).

What `viewing` gives the pages and `fcon connections`, and `sides_shown` arranges by side. A
secret's value is never among them.
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class Source(StrEnum):
    """Where a setting's value in force comes from."""

    OPERATOR = "operator"
    CODE = "code"
    NOT_SET = "not set"


@dataclass(frozen=True)
class ShownSetting:
    """One setting's value in force (None when not set), its source, for an operator's who and when, and its version.

    `has_default` says whether the code gives it a value, which clearing the operator's brings back.
    """

    setting: str
    value: str | None
    source: Source
    changed_by: str | None
    changed_at: datetime | None
    version: int
    has_default: bool = False


@dataclass(frozen=True)
class ShownSecret:
    """One secret: whether it is set, who set it last and when, and its version; never its value.

    `addresses_fingerprint` is of the addresses a sign-in's secret was saved for; None for any other.
    """

    secret: str
    is_set: bool
    changed_by: str | None
    changed_at: datetime | None
    version: int
    addresses_fingerprint: str | None = field(default=None, repr=False)
