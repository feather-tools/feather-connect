"""Which of two copies of a record is newer, told by their tickets (newest-version-wins, design decisions 1 and 2; ADR 0053).

A ticket is a number from the database sequence `fcon.read_ticket`. A read draws one before it
asks its source (*asked*) and one when it stores the answer (*answered*). Plain values here, no
database and no clock: the seal compares each copy it holds with the kept record's tickets.
"""

from dataclasses import dataclass
from typing import Literal

type Order = Literal["newer", "older", "not_sure", "same"]


@dataclass(frozen=True)
class Tickets:
    """The tickets of one answer: drawn before its question went out, and when its answer was stored."""

    asked: int
    answered: int


def compare(copy: Tickets, kept: Tickets | None, *, same_content: bool) -> Order:
    """How a copy stands against the kept record, whose tickets are `kept` (None: kept before the upgrade).

    The same content changes nothing ("same"). A copy asked after the kept answer, or answering
    the same question (the later one wins), is "newer"; one answered before the kept one was
    asked is "older"; any other overlapped it, and with other content the hub is "not_sure".
    """
    if same_content:
        return "same"
    if kept is None or copy.asked > kept.answered or copy.asked == kept.asked:
        return "newer"
    if copy.answered < kept.asked:
        return "older"
    return "not_sure"


def later_of(kept: Tickets | None, copy: Tickets) -> Tickets:
    """The kept tickets moved up by a copy of the same content: the later of each."""
    if kept is None:
        return copy
    return Tickets(max(kept.asked, copy.asked), max(kept.answered, copy.answered))
