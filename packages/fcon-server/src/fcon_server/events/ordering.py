"""Which of a record's events counts (events-and-readiness, design decision 4, "A record's newest event kept").

The owner's choice A, 17-Dec-2026: an event older than the one kept for its record's key is
never sealed, so a retried old event arriving late never overwrites a newer one. Plain rules on
values: the event seal (`fcon_server.worker.event_seals`) reads the marks and applies them.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class EventMark:
    """What orders a record's events: the source's own number, and the event's own time, each when it gave one."""

    sequence: int | None = None
    time: datetime | None = None


def is_older(event: EventMark, kept: EventMark) -> bool:
    """Whether `event` is older than `kept`, so it adds nothing to it.

    By the numbers when both have one, else by the own times when both have one; equal is older.
    An event that can't be compared that way is never older: it counts as it comes.
    """
    if event.sequence is not None and kept.sequence is not None:
        return event.sequence <= kept.sequence
    if event.time is not None and kept.time is not None:
        return event.time <= kept.time
    return False


def newest(marks: Sequence[EventMark]) -> int:
    """The place of the event that counts among a key's events, given in the order they were stored.

    Each event replaces the one counting so far unless it is older than it.
    """
    counting = 0
    for place, mark in enumerate(marks):
        if place and not is_older(mark, marks[counting]):
            counting = place
    return counting
