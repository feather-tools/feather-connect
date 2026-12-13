"""A schedule's shape (`fcon_sdk.core.schedules`): five cron fields, or an interval of a minute or more."""

import pytest

from fcon_sdk.core.schedules import Cron, Interval, ScheduleError, read_schedule


def test_a_star_takes_every_value_of_its_field():
    cron = read_schedule("* * * * *")

    assert isinstance(cron, Cron)
    assert cron.minutes == frozenset(range(60))
    assert cron.hours == frozenset(range(24))
    assert cron.days == frozenset(range(1, 32))
    assert cron.months == frozenset(range(1, 13))
    assert cron.weekdays == frozenset(range(7))


@pytest.mark.parametrize(
    ("field", "minutes"),
    [
        ("5", {5}),
        ("0,30", {0, 30}),
        ("10-12", {10, 11, 12}),
        ("*/20", {0, 20, 40}),
        ("10-30/10", {10, 20, 30}),
        ("50/5", {50, 55}),
        ("1,40-41,*/30", {0, 1, 30, 40, 41}),
    ],
)
def test_a_field_takes_values_lists_ranges_and_steps(field: str, minutes: set[int]):
    cron = read_schedule(f"{field} * * * *")

    assert isinstance(cron, Cron)
    assert cron.minutes == minutes


def test_seven_is_sunday_as_zero_is():
    cron = read_schedule("0 0 * * 5-7")

    assert isinstance(cron, Cron)
    assert cron.weekdays == {5, 6, 0}


@pytest.mark.parametrize(
    ("schedule", "either"), [("0 0 1 * 1", True), ("0 0 * * 1", False), ("0 0 1 * *", False), ("0 0 */2 * 1", False)]
)
def test_day_of_month_or_day_of_week_when_both_are_restricted(schedule: str, either: bool):
    cron = read_schedule(schedule)

    assert isinstance(cron, Cron)
    assert cron.either_day == either


@pytest.mark.parametrize(
    ("schedule", "seconds"),
    [("every 1m", 60), ("every 15m", 900), ("every 2h", 7200), ("every 1d", 86400), ("every 90s", 90)],
)
def test_an_interval_is_its_length_in_seconds(schedule: str, seconds: int):
    interval = read_schedule(schedule)

    assert isinstance(interval, Interval)
    assert interval.seconds == seconds


@pytest.mark.parametrize(
    ("typed", "canonical"),
    [("*/15  8-18 * * 1-5", "*/15 8-18 * * 1-5"), ("every  015m", "every 15m"), (" every 2h ", "every 2h")],
)
def test_a_schedule_is_spelled_canonically(typed: str, canonical: str):
    assert str(read_schedule(typed)) == canonical


@pytest.mark.parametrize("schedule", ["every 30s", "every 59s", "every 0m"])
def test_an_interval_under_a_minute_is_refused_as_coming_later(schedule: str):
    with pytest.raises(ScheduleError) as refused:
        read_schedule(schedule)

    assert refused.value.too_short


@pytest.mark.parametrize(
    "schedule",
    [
        "0 6 * *",
        "0 6 * * * *",
        "daily",
        "0 6 * * MON",
        "",
        "60 * * * *",
        "* 24 * * *",
        "* * 0 * *",
        "* * * 13 *",
        "* * * * 8",
        "5-1 * * * *",
        "*/0 * * * *",
        "1,,2 * * * *",
        "every 15",
        "every m",
        "every 5w",
    ],
)
def test_anything_else_is_refused(schedule: str):
    with pytest.raises(ScheduleError) as refused:
        read_schedule(schedule)

    assert not refused.value.too_short


def test_an_interval_of_366_days_is_the_longest_taken():
    interval = read_schedule("every 366d")

    assert isinstance(interval, Interval)
    assert interval.seconds == 366 * 86400


@pytest.mark.parametrize("schedule", ["every 367d", "every 9999999d", "every 999999999s"])
def test_an_interval_over_366_days_is_refused_as_too_long(schedule: str):
    with pytest.raises(ScheduleError) as refused:
        read_schedule(schedule)

    assert refused.value.too_long
