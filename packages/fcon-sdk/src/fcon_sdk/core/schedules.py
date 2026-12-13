"""A flow's schedule, read (scheduler design decision 3): five cron fields, or an interval of a minute or more.

One rule for the flow library, which checks a flow's `schedule` when it is made, and for the
server, which checks an operator's value and works out the start times
(`fcon_server.engine.schedules`). Cron fields are minute, hour, day of month, month and day of
week, each `*`, a number, a range `a-b`, a step `*/n`, `a-b/n` or `a/n`, or a list of those; day
of week 0 or 7 is Sunday. Names of months and days are not taken. An interval is `every <n><unit>`,
the unit `s`, `m`, `h` or `d`; one under a minute is refused, as coming later (the owner's answer
on #44, 8-Dec-2026).
"""

import re
from dataclasses import dataclass

WHAT_A_SCHEDULE_IS = "five cron fields, such as 0 6 * * *, or an interval of a minute or more, such as every 15m"
TOO_SHORT = "intervals under a minute come later"
SHORTEST_INTERVAL_S = 60
TOO_LONG = "intervals over 366 days are not taken"
LONGEST_INTERVAL_S = 366 * 86400  # a year and a day at most: anything longer is a typing mistake, and overflows

_UNIT_S = {"s": 1, "m": 60, "h": 3600, "d": 86400}
_INTERVAL = re.compile(r"every\s+(\d{1,9})([smhd])")
_PART = re.compile(r"(\*|\d{1,2}(?:-\d{1,2})?)(?:/(\d{1,2}))?")
# Each field's least and greatest value: minute, hour, day of month, month, day of week.
_BOUNDS = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
_SUNDAY_TOO = 7


class ScheduleError(ValueError):
    """A text that is not a schedule; `too_short` for an interval under a minute, `too_long` for one over 366 days."""

    def __init__(self, text: str, *, too_short: bool = False, too_long: bool = False) -> None:
        why = TOO_SHORT if too_short else TOO_LONG if too_long else "a schedule is " + WHAT_A_SCHEDULE_IS
        super().__init__(f"{text!r} is not a schedule: {why}")
        self.too_short = too_short
        self.too_long = too_long


@dataclass(frozen=True)
class Cron:
    """Five cron fields, as the values each takes; `either_day` when day of month and day of week both restrict.

    Then a day matches when either does, as cron does; otherwise when both do.
    """

    text: str
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]
    either_day: bool

    def __str__(self) -> str:
        """The schedule's canonical spelling: its five fields, one space apart."""
        return self.text


@dataclass(frozen=True)
class Interval:
    """A fixed interval, in seconds, counted from the Unix epoch; `text` its canonical spelling."""

    text: str
    seconds: int

    def __str__(self) -> str:
        """The interval's canonical spelling: `every`, the number without leading zeros, its unit."""
        return self.text


type Schedule = Cron | Interval


def read_schedule(text: str) -> Schedule:
    """The schedule `text` spells; raises `ScheduleError` for anything else."""
    text = text.strip()
    if text.startswith("every"):
        return _interval(text)
    fields = text.split()
    if len(fields) != len(_BOUNDS):
        raise ScheduleError(text)
    minutes, hours, days, months, weekdays = (
        _field(text, field, least, most) for field, (least, most) in zip(fields, _BOUNDS, strict=True)
    )
    if _SUNDAY_TOO in weekdays:
        weekdays = (weekdays - {_SUNDAY_TOO}) | {0}
    either_day = not fields[2].startswith("*") and not fields[4].startswith("*")
    return Cron(" ".join(fields), minutes, hours, days, months, weekdays, either_day)


def _interval(text: str) -> Interval:
    """The interval `text` spells; raises `ScheduleError` for another text or one under a minute."""
    found = _INTERVAL.fullmatch(text)
    if found is None:
        raise ScheduleError(text)
    seconds = int(found[1]) * _UNIT_S[found[2]]
    if seconds < SHORTEST_INTERVAL_S:
        raise ScheduleError(text, too_short=True)
    if seconds > LONGEST_INTERVAL_S:
        raise ScheduleError(text, too_long=True)
    return Interval(f"every {int(found[1])}{found[2]}", seconds)


def _field(text: str, field: str, least: int, most: int) -> frozenset[int]:
    """The values one cron field takes, between `least` and `most`; raises `ScheduleError` for a bad one."""
    values: set[int] = set()
    for part in field.split(","):
        found = _PART.fullmatch(part)
        if found is None:
            raise ScheduleError(text)
        span, step = found[1], int(found[2] or 1)
        first, last = (least, most) if span == "*" else _span(span, most=most if found[2] else None)
        if not least <= first <= last <= most or step == 0:
            raise ScheduleError(text)
        values.update(range(first, last + 1, step))
    return frozenset(values)


def _span(span: str, *, most: int | None) -> tuple[int, int]:
    """The first and last value of `a` or `a-b`; `a` alone runs to `most` when a step follows it."""
    first, _, last = span.partition("-")
    if last:
        return int(first), int(last)
    return int(first), int(first) if most is None else most
