"""A schedule's start times (scheduler design decision 3), for the scheduler's tick.

A cron schedule is matched against the wall clock of the flow's time zone: a local time the
clocks skip (they go forward) starts at the first valid instant after the gap, and a local time
that happens twice (they go back) starts once, at its first occurrence (`fold=0`). An interval
counts from midnight UTC on 1 January 1970, whatever the time zone. What a schedule is, is the
flow library's rule (`fcon_sdk.core.schedules`).
"""

from collections.abc import Iterator
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fcon_sdk.core.schedules import Cron, Interval, ScheduleError, read_schedule

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_DAY = timedelta(days=1)


class UnreadableScheduleError(ValueError):
    """A schedule, or a time zone, that can't be read: one stored before today's rule, or a zone Python doesn't know."""


def starts_between(schedule: str, zone: str, after: datetime, until: datetime) -> Iterator[datetime]:
    """Each start of `schedule` in the time zone `zone` in `(after, until]`, oldest first, in UTC.

    Raises `UnreadableScheduleError` at once, before giving any start, for a schedule or a time
    zone that can't be read.
    """
    try:
        read = read_schedule(schedule)
        local = ZoneInfo(zone)
    except (ScheduleError, ZoneInfoNotFoundError, ValueError) as err:
        raise UnreadableScheduleError(f"schedule {schedule!r} in time zone {zone!r}: {err}") from None
    if isinstance(read, Interval):
        return _interval_starts(read, after, until)
    return _cron_starts(read, local, after, until)


def _interval_starts(interval: Interval, after: datetime, until: datetime) -> Iterator[datetime]:
    """The interval's starts in `(after, until]`: the whole multiples of it since the epoch."""
    step = timedelta(seconds=interval.seconds)
    start = _EPOCH + ((after - _EPOCH) // step + 1) * step
    while start <= until:
        yield start
        start += step


def _cron_starts(cron: Cron, zone: ZoneInfo, after: datetime, until: datetime) -> Iterator[datetime]:
    """The cron schedule's starts in `(after, until]`, day by day in local time; times in one gap start once."""
    day, last_day = after.astimezone(zone).date(), until.astimezone(zone).date()
    previous = None
    while day <= last_day:
        if _day_matches(cron, day):
            for hour in sorted(cron.hours):
                for minute in sorted(cron.minutes):
                    start = _instant(datetime.combine(day, time(hour, minute)), zone)
                    if after < start <= until and start != previous:
                        previous = start
                        yield start
        day += _DAY


def _day_matches(cron: Cron, day: date) -> bool:
    """Whether the schedule runs on `day`: its month, and its day of month and day of week, by "or" or by "and"."""
    if day.month not in cron.months:
        return False
    by_date = day.day in cron.days
    by_weekday = day.isoweekday() % 7 in cron.weekdays
    return (by_date or by_weekday) if cron.either_day else (by_date and by_weekday)


def _instant(wall: datetime, zone: ZoneInfo) -> datetime:
    """The instant, in UTC, of the local time `wall`: its first occurrence, or the end of the gap it falls in."""
    first = wall.replace(tzinfo=zone, fold=0).astimezone(UTC)
    if first.astimezone(zone).replace(tzinfo=None) == wall:
        return first
    return _gap_end(wall, zone, first)


def _gap_end(wall: datetime, zone: ZoneInfo, after_gap: datetime) -> datetime:
    """The instant the clocks jumped over `wall`: searched to the second between its two readings.

    `after_gap` reads `wall` with the offset before the jump, which lands after it; with the
    offset after the jump it lands before.
    """
    before_gap = wall.replace(tzinfo=zone, fold=1).astimezone(UTC)
    offset_after = after_gap.astimezone(zone).utcoffset()
    while after_gap - before_gap > timedelta(seconds=1):
        middle = before_gap + (after_gap - before_gap) / 2
        if middle.astimezone(zone).utcoffset() == offset_after:
            after_gap = middle
        else:
            before_gap = middle
    return after_gap.replace(microsecond=0)
