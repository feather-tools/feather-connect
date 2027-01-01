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
    READ_SIDE = "read side"  # the write side's client id taken from the read side's (issue 218)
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
    `entered_for` is of the addresses its side is shown with, which one entered now would go to (issue 159);
    None for a secret of no sign-in, or of a side whose operator chooses how it signs in.
    For the write side's client secret where the write side takes the read side's client (issue
    218): `from_read_side` says it is not set and the read side's is in force; `read_side_elsewhere`
    that it is not set and the read side's is saved for other addresses, so none is; `can_clear`
    that it is set and clearing it brings back the read side's.
    """

    secret: str
    is_set: bool
    changed_by: str | None
    changed_at: datetime | None
    version: int
    addresses_fingerprint: str | None = field(default=None, repr=False)
    from_read_side: bool = False
    read_side_elsewhere: bool = False
    can_clear: bool = False
    entered_for: str | None = field(default=None, repr=False)
