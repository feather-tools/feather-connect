"""A schedule's start times (scheduler design decision 3): cron in local time, intervals from the epoch."""

from datetime import UTC, datetime

import pytest

from fcon_server.engine.schedules import UnreadableScheduleError, starts_between


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def starts(schedule: str, zone: str, after: str, until: str) -> list[str]:
    found = starts_between(schedule, zone, utc(after), utc(until))
    return [start.astimezone(UTC).strftime("%Y-%m-%d %H:%M") for start in found]


def test_a_cron_schedule_starts_after_the_first_time_up_to_the_last_oldest_first():
    assert starts("*/15 * * * *", "UTC", "2026-12-08 10:00", "2026-12-08 10:45") == [
        "2026-12-08 10:15",
        "2026-12-08 10:30",
        "2026-12-08 10:45",
    ]


def test_a_cron_schedule_runs_in_its_time_zones_wall_clock():
    assert starts("0 6 * * *", "Europe/Paris", "2026-12-07 06:00", "2026-12-09 06:00") == [
        "2026-12-08 05:00",
        "2026-12-09 05:00",
    ]


def test_a_cron_schedule_reaches_into_the_next_month():
    assert starts("0 0 1 * *", "UTC", "2026-12-15 00:00", "2027-02-15 00:00") == [
        "2027-01-01 00:00",
        "2027-02-01 00:00",
    ]


def test_day_of_month_or_day_of_week_when_both_are_restricted():
    # 1 December 2026 is a Tuesday; the Mondays are the 7th and 14th.
    assert starts("0 0 1 * 1", "UTC", "2026-11-30 12:00", "2026-12-14 12:00") == [
        "2026-12-01 00:00",
        "2026-12-07 00:00",
        "2026-12-14 00:00",
    ]


def test_day_of_month_and_day_of_week_when_one_is_a_star():
    assert starts("0 0 */1 * 1", "UTC", "2026-11-30 12:00", "2026-12-14 12:00") == [
        "2026-12-07 00:00",
        "2026-12-14 00:00",
    ]


def test_a_time_the_clocks_skip_runs_at_the_first_valid_instant_after_the_gap():
    # Europe/London goes from 01:00 GMT to 02:00 BST on 29 March 2026, at 01:00 UTC.
    assert starts("30 1 * * *", "Europe/London", "2026-03-28 12:00", "2026-03-29 12:00") == ["2026-03-29 01:00"]


def test_times_in_one_gap_make_one_start():
    assert starts("*/20 1-2 * * *", "Europe/London", "2026-03-29 00:30", "2026-03-29 01:30") == [
        "2026-03-29 01:00",
        "2026-03-29 01:20",
    ]


def test_a_time_that_happens_twice_runs_once_at_its_first_occurrence():
    # Europe/London goes from 02:00 BST back to 01:00 GMT on 25 October 2026, at 01:00 UTC.
    assert starts("30 1 * * *", "Europe/London", "2026-10-24 12:00", "2026-10-25 12:00") == ["2026-10-25 00:30"]


def test_an_interval_counts_from_the_epoch():
    assert starts("every 15m", "UTC", "2026-12-08 10:07", "2026-12-08 10:45") == [
        "2026-12-08 10:15",
        "2026-12-08 10:30",
        "2026-12-08 10:45",
    ]


def test_a_time_zone_does_not_move_an_interval():
    assert starts("every 1d", "Asia/Tokyo", "2026-12-07 12:00", "2026-12-09 12:00") == [
        "2026-12-08 00:00",
        "2026-12-09 00:00",
    ]


def test_nothing_starts_in_an_empty_span():
    assert starts("* * * * *", "UTC", "2026-12-08 10:00", "2026-12-08 10:00") == []


@pytest.mark.parametrize(("schedule", "zone"), [("daily", "UTC"), ("every 30s", "UTC"), ("* * * * *", "Mars/Olympus")])
def test_a_schedule_or_time_zone_that_cannot_be_read_is_refused(schedule: str, zone: str):
    with pytest.raises(UnreadableScheduleError):
        starts(schedule, zone, "2026-12-08 10:00", "2026-12-08 11:00")


def test_a_cron_schedule_starts_only_in_its_months():
    assert starts("0 0 1 2,4 *", "UTC", "2027-01-15 00:00", "2027-05-15 00:00") == [
        "2027-02-01 00:00",
        "2027-04-01 00:00",
    ]
