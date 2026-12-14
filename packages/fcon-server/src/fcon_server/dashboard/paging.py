"""Paging by key (convention 14; basic-dashboard, design decision 2): a row's time and id, carried in a page's address.

A key that does not read back as one, such as one a visitor typed, is no key: the list starts
from its first page.
"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

SEPARATOR = "~"


@dataclass(frozen=True)
class Key:
    """Where a page of a list ordered by time, then id, ends: the last row's time and id."""

    at: datetime
    id: UUID

    def text(self) -> str:
        """The key as it goes in an address."""
        return f"{self.at.isoformat()}{SEPARATOR}{self.id}"


def parse_key(text: str | None) -> Key | None:
    """The key written as `text` by `Key.text`, or None for none or one that does not read back."""
    if not text:
        return None
    at, _, row_id = text.partition(SEPARATOR)
    try:
        key = Key(datetime.fromisoformat(at), UUID(row_id))
    except ValueError:
        return None
    return key if key.at.tzinfo is not None else None
