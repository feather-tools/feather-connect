"""The budget rules as plain values (call-budgets, design decisions 4, 5 and 7): no database, no clock.

What a priority may take of each limit, how big a block of calls is, which windows have no room
for it, how long it lasts, and when one call could never fit (R6.12). In a budget with a kept share,
urgent work (started by hand or by an event) and scheduled work each leave the other its share of
every limit (ADR 0056): each is held to the rest, counted on its own. The budget service
(`fcon_server.budgets.blocks`) reads the rows and the database's clock and asks these.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

type Priority = Literal["high", "normal"]
type Length = Literal["second", "minute", "hour", "day"]

LENGTHS: tuple[Length, ...] = ("second", "minute", "hour", "day")  # shortest first, which is also the lock order
SECONDS: dict[Length, int] = {"second": 1, "minute": 60, "hour": 3600, "day": 86400}
LONGEST_BLOCK = 50  # calls: a block is never bigger (#42 point 7)
SHARE_OF_LIMIT = 10  # a block is at most a tenth of the smallest limit (design decision 5)
KEPT_PERCENT = 10  # of each limit, kept by urgent and by scheduled work for the other (ADR 0056)
BLOCK_LASTS_S = 10.0  # a block is short-lived, so it never holds the reserve and a new limit binds it soon
SHORT_WAIT_S = 2.0  # a wait no longer than this is waited in place by the supervisor, not parked (convention 19)
PARKED_LENGTHS: tuple[Length, ...] = tuple(length for length in LENGTHS if SECONDS[length] > SHORT_WAIT_S)
_PER = {"second": "a second", "minute": "a minute", "hour": "an hour", "day": "a day"}


@dataclass(frozen=True)
class Limits:
    """A budget's limits, each over one window and optional, and the share of each kept for high priority.

    `reserved_percent` is a whole percent, 0 to 90. `kept_percent` is what urgent and scheduled work
    each leave the other (`KEPT_PERCENT`), none unless the budget's source can fetch by key. No limit
    set: nothing is limited.
    """

    per_second: int | None = None
    per_minute: int | None = None
    per_hour: int | None = None
    per_day: int | None = None
    reserved_percent: int = 0
    kept_percent: int = 0

    def limit(self, length: Length) -> int | None:
        """The limit over the window `length`, or None when it has none."""
        return {"second": self.per_second, "minute": self.per_minute, "hour": self.per_hour, "day": self.per_day}[
            length
        ]

    def limited(self) -> tuple[tuple[Length, int], ...]:
        """Each window with a limit and its limit, shortest first."""
        return tuple((length, limit) for length in LENGTHS if (limit := self.limit(length)) is not None)

    def allowed(self, length: Length, priority: Priority) -> int | None:
        """The calls urgent work of `priority`, or scheduled work of it, may use in the window `length` by itself.

        What the priority may use in all, less the share kept for the other, rounded down, and never
        the last call: 100 calls leave 90 to each, and 9 calls or fewer keep none. None for a window
        without a limit.
        """
        whole = self.allowed_in_all(length, priority)
        limit = self.limit(length)
        if whole is None or limit is None:
            return None
        return whole - max(0, min(limit * self.kept_percent // 100, whole - 1))

    def allowed_in_all(self, length: Length, priority: Priority) -> int | None:
        """The calls work of `priority` may use in the window `length`: high the whole limit, normal the rest after the reserve.

        The reserve is rounded up: 10 calls with 30% reserved leaves 7 for normal priority. None
        for a window without a limit.
        """
        limit = self.limit(length)
        if limit is None or priority == "high":
            return limit
        return limit - math.ceil(limit * self.reserved_percent / 100)


def smallest_allowance(
    limits: Limits, priority: Priority, lengths: tuple[Length, ...] = LENGTHS
) -> tuple[int, Length] | None:
    """The fewest calls any limited window of `lengths` lets work of `priority` use, and that window; None when none is limited.

    A batch planned within it can always finish in one window (call-budgets, design decision 9).
    Ties go to the shorter window.
    """
    allowances: list[tuple[int, Length]] = [
        (limits.allowed(length, priority) or 0, length) for length, _ in limits.limited() if length in lengths
    ]
    if not allowances:
        return None
    return min(allowances, key=lambda allowance: allowance[0])


def longest_allowance(limits: Limits, priority: Priority, lengths: tuple[Length, ...]) -> tuple[int, Length] | None:
    """The calls the longest limited window of `lengths` lets work of `priority` use, and that window; None when none is limited.

    Work spending more than that without progress could never finish, however its calls spread
    over shorter windows (adversarial round 4); a shorter window's replays are caught by the
    task's waits without progress instead.
    """
    limited: list[Length] = [length for length in lengths if any(length == each for each, _ in limits.limited())]
    if not limited:
        return None
    longest = max(limited, key=lambda length: SECONDS[length])
    return limits.allowed(longest, priority) or 0, longest


def calls_per(calls: int, length: Length) -> str:
    """A number of calls over a window, as people read it: "1,000 calls per hour", "1 call per day"."""
    return f"{calls:,} {'call' if calls == 1 else 'calls'} per {length}"


def leaves_nothing_for_normal(limits: Limits) -> str | None:
    """Why the reserve leaves no call for normal priority in a limited window, naming it; None when every one leaves some.

    Such limits would make every normal-priority call one that never fits.
    """
    for length, limit in limits.limited():
        if (limits.allowed(length, "normal") or 0) < 1:
            return f"{limit} {_PER[length]} with {limits.reserved_percent}% reserved leaves no calls for normal-priority work"
    return None


def counted_lengths(limits: Limits) -> tuple[Length, ...]:
    """The windows a take counts, shortest first: each limited one, and the day always (design decision 3)."""
    return tuple(length for length in LENGTHS if length == "day" or limits.limit(length) is not None)


def block_size(limits: Limits, *, want: int, cost: int) -> int:
    """The calls of a block: as many as wanted, at most 50 and a tenth of the smallest limit, never below the cost.

    A tenth of the smallest limit is at least one call, so a limit of 4 a second makes blocks of
    one call each; and a block always holds the call that asked for it.
    """
    size = min(want, LONGEST_BLOCK)
    limited = limits.limited()
    if limited:
        smallest = min(limit for _, limit in limited)
        size = min(size, max(1, smallest // SHARE_OF_LIMIT))
    return max(size, cost)


@dataclass(frozen=True)
class Used:
    """The calls a window has used: in all, and by work of the asker's own sort, urgent or scheduled (ADR 0056)."""

    in_all: int = 0
    by_its_sort: int = 0


def _room(limits: Limits, priority: Priority, length: Length, used: Used) -> int:
    """The calls a limited window still has for work of `priority`: within what all may use, and within its own sort's part."""
    in_all = (limits.allowed_in_all(length, priority) or 0) - used.in_all
    return min(in_all, (limits.allowed(length, priority) or 0) - used.by_its_sort)


def full_windows(limits: Limits, priority: Priority, used: Mapping[Length, Used], *, calls: int) -> tuple[Length, ...]:
    """The limited windows, shortest first, with no room for `calls` more at `priority`, given the calls each has `used`."""
    return tuple(
        length for length, _ in limits.limited() if calls > _room(limits, priority, length, used.get(length, Used()))
    )


def room_left(limits: Limits, priority: Priority, used: Mapping[Length, Used]) -> int | None:
    """The fewest calls any limited window still has room for at `priority`, given what each has `used`; None when none is limited."""
    rooms = [_room(limits, priority, length, used.get(length, Used())) for length, _ in limits.limited()]
    return min(rooms) if rooms else None


def block_lasts_s(*, to_shortest_end_s: float) -> float:
    """How long a block lasts: until its shortest window ends, and at most 10 seconds at any priority.

    A high-priority block too, else one taken before a limit was set or lowered goes on spending
    past it for up to a day (adversarial round 2).
    """
    return min(to_shortest_end_s, BLOCK_LASTS_S)


def _allowance(limits: Limits, budget: str, length: Length, priority: Priority) -> tuple[int, str]:
    """The calls `priority` may use over `length`, and how a reason says it: "shop-api allows 10 a second"."""
    allowed = limits.allowed(length, priority)
    limit = limits.limit(length)
    assert allowed is not None and limit is not None  # noqa: S101 - asked only of a limited window
    said = f"{budget} allows {allowed} {_PER[length]}"
    if limits.allowed_in_all(length, priority) != limit:
        said += " at normal priority"
    if allowed != limits.allowed_in_all(length, priority):
        said += ", the rest kept so urgent and scheduled work can't stop each other"
    return allowed, said


def never_fits(limits: Limits, budget: str, priority: Priority, *, cost: int) -> str | None:
    """Why one call counted as `cost` could never be made at `priority`, naming the window; None when it fits."""
    for length, _ in limits.limited():
        allowed, said = _allowance(limits, budget, length, priority)
        if cost > allowed:
            return f"one call counts as {cost} and {said}"
    return None
