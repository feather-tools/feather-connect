"""Readiness's rules as plain values (events-and-readiness, design decisions 5 to 7; spec: events-and-readiness).

A period's bounds in its time zone; a dataset read through a period for each way it is read
(by change stamp, whole, fed by events), delivered through a route; what a period waits for;
the readiness interval; what late data does. No database: the facts are given as values.
"""

from datetime import UTC, datetime, timedelta

import pytest

from fcon_server.events.readiness_rules import (
    INTERVAL,
    SWITCHED_OFF,
    EventsSeen,
    Period,
    Seen,
    SliceSeen,
    Waited,
    assessed,
    held_by_interval,
    interval_text,
    is_late,
    is_read_through,
    late_move,
    period_of,
    periods_over,
    waiting_text,
)

DAY = Period(datetime(2026, 10, 18, tzinfo=UTC), datetime(2026, 10, 19, tzinfo=UTC))
AFTER = datetime(2026, 10, 19, 6, tzinfo=UTC)  # a read that started the morning after
DURING = datetime(2026, 10, 18, 22, tzinfo=UTC)  # a read that started before the day ended
NOW = datetime(2026, 10, 19, 12, tzinfo=UTC)

ORDERS = Waited("shop.orders", "full")
BY_STAMP = Waited("shop.orders", "cursor", look_back=timedelta(hours=1))
PUSHED = Waited("shop.orders", "events")
DELIVERED = Waited("shop.orders", "full", route="shop.warehouse")


def day_slice(read_at: datetime | None, day: int = 18) -> SliceSeen:
    starts = datetime(2026, 10, day, tzinfo=UTC)
    return SliceSeen("", starts, starts + timedelta(days=1), read_at)


def events(**seen: object) -> EventsSeen:
    defaults: dict[str, object] = {"count": 2, "open": 0, "last_stored_at": NOW - timedelta(minutes=5)}
    return EventsSeen(**(defaults | seen))  # type: ignore[arg-type]


# -- periods ------------------------------------------------------------------------------------


def test_a_day_period_runs_from_midnight_to_midnight_in_its_time_zone():
    period = period_of(datetime(2026, 10, 18, 3, tzinfo=UTC), "day", "Europe/Berlin")

    assert period == Period(datetime(2026, 10, 17, 22, tzinfo=UTC), datetime(2026, 10, 18, 22, tzinfo=UTC))


def test_the_day_the_clocks_go_back_is_25_hours_long():
    period = period_of(datetime(2026, 10, 25, 12, tzinfo=UTC), "day", "Europe/Berlin")

    assert period.ends_at - period.starts_at == timedelta(hours=25)


def test_an_hour_period_starts_at_the_hour_in_its_time_zone():
    period = period_of(datetime(2026, 10, 18, 10, 50, tzinfo=UTC), "hour", "Asia/Kolkata")

    assert period == Period(datetime(2026, 10, 18, 10, 30, tzinfo=UTC), datetime(2026, 10, 18, 11, 30, tzinfo=UTC))


def test_the_periods_over_a_span_are_each_period_it_overlaps():
    found = periods_over(datetime(2026, 10, 18, 22, tzinfo=UTC), datetime(2026, 10, 20, 1, tzinfo=UTC), "day", "UTC")

    assert [period.starts_at.day for period in found] == [18, 19, 20]


# -- read through --------------------------------------------------------------------------------


def test_a_dataset_read_whole_is_read_through_when_its_slice_was_read_after_the_period_ended():
    assert is_read_through(ORDERS, Seen(slices=(day_slice(AFTER),)), DAY, NOW)


def test_a_dataset_read_whole_is_not_read_through_while_one_slice_was_read_only_during_the_period():
    seen = Seen(slices=(day_slice(AFTER), SliceSeen("", DAY.starts_at, DAY.ends_at, DURING)))

    assert not is_read_through(ORDERS, seen, DAY, NOW)


def test_a_dataset_read_whole_is_not_read_through_with_no_slice_of_the_period():
    assert not is_read_through(ORDERS, Seen(), DAY, NOW)


def test_a_slice_never_read_holds_a_dataset_read_whole_back():
    assert not is_read_through(ORDERS, Seen(slices=(day_slice(None),)), DAY, NOW)


def test_a_dataset_read_by_change_stamp_is_read_through_once_a_read_started_after_the_look_back():
    seen = Seen(slices=(SliceSeen("", None, None, AFTER),), dataset_last_read_at=DAY.ends_at + timedelta(hours=1))

    assert is_read_through(BY_STAMP, seen, DAY, NOW)


def test_a_dataset_read_by_change_stamp_waits_for_its_look_back():
    seen = Seen(slices=(SliceSeen("", None, None, AFTER),), dataset_last_read_at=DAY.ends_at + timedelta(minutes=59))

    assert not is_read_through(BY_STAMP, seen, DAY, NOW)


def test_a_dataset_read_by_change_stamp_with_no_slice_of_the_split_value_is_not_read_through():
    assert not is_read_through(BY_STAMP, Seen(dataset_last_read_at=AFTER), DAY, NOW)


def test_a_dataset_read_by_change_stamp_never_read_is_not_read_through():
    assert not is_read_through(BY_STAMP, Seen(slices=(SliceSeen("", None, None, None),)), DAY, NOW)


def test_pushed_data_is_read_through_once_the_period_ended_and_no_event_came_for_the_quiet_time():
    seen = Seen(events=events(last_stored_at=NOW - timedelta(seconds=11)))

    assert is_read_through(PUSHED, seen, DAY, NOW, quiet=timedelta(seconds=10))


def test_pushed_data_is_not_read_through_while_events_still_come():
    seen = Seen(events=events(last_stored_at=NOW - timedelta(seconds=9)))

    assert not is_read_through(PUSHED, seen, DAY, NOW, quiet=timedelta(seconds=10))


def test_pushed_data_is_not_read_through_while_an_event_of_the_period_waits_or_failed():
    assert not is_read_through(PUSHED, Seen(events=events(open=1)), DAY, NOW)


def test_pushed_data_is_not_read_through_with_no_event_in_the_period():
    assert not is_read_through(PUSHED, Seen(events=events(count=0)), DAY, NOW)


def test_pushed_data_is_not_read_through_before_its_period_ends():
    assert not is_read_through(PUSHED, Seen(events=events()), DAY, DURING)


def test_a_dataset_named_with_a_route_is_not_through_while_a_delivery_to_it_is_open():
    seen = Seen(slices=(day_slice(AFTER),), deliveries_open=True)

    assert not is_read_through(DELIVERED, seen, DAY, NOW)


def test_a_dataset_named_with_a_route_is_through_once_its_deliveries_are_done():
    assert is_read_through(DELIVERED, Seen(slices=(day_slice(AFTER),)), DAY, NOW)


# -- what a period waits for -------------------------------------------------------------------------


def test_a_dataset_is_named_by_its_full_name_when_waited_for():
    assert waiting_text(ORDERS) == "shop.orders"


def test_a_dataset_named_with_a_route_is_waited_for_until_it_reaches_the_route():
    assert waiting_text(DELIVERED) == "shop.orders to reach shop.warehouse"


def test_a_period_waits_for_the_datasets_not_yet_through():
    assert assessed(["shop.order-lines"], is_closed=False, is_on=True) == ("waiting", ["shop.order-lines"])


def test_a_period_with_every_dataset_through_is_ready():
    assert assessed([], is_closed=False, is_on=True) == ("ready", [])


def test_a_closed_period_is_ready_whatever_it_waited_for():
    assert assessed(["shop.orders"], is_closed=True, is_on=True) == ("ready", [])


def test_a_period_of_a_flow_switched_off_waits_saying_so():
    assert assessed([], is_closed=False, is_on=False) == ("waiting", [SWITCHED_OFF])


def test_a_period_of_a_flow_switched_off_still_names_what_it_waits_for():
    assert assessed(["shop.orders"], is_closed=False, is_on=False) == ("waiting", ["shop.orders", SWITCHED_OFF])


# -- the readiness interval ----------------------------------------------------------------------------


def test_a_flow_fired_less_than_its_interval_ago_is_held():
    assert held_by_interval(NOW - timedelta(minutes=59), [timedelta(hours=1)], NOW)


def test_the_longest_interval_of_the_datasets_waited_for_counts():
    assert held_by_interval(NOW - timedelta(minutes=10), [timedelta(minutes=5), timedelta(hours=1)], NOW)


def test_a_flow_fired_its_interval_ago_is_not_held():
    assert not held_by_interval(NOW - timedelta(hours=1), [timedelta(hours=1)], NOW)


def test_a_flow_never_fired_is_not_held():
    assert not held_by_interval(None, [timedelta(hours=1)], NOW)


def test_a_period_held_by_the_interval_says_how_long_it_is():
    assert interval_text([timedelta(minutes=5), timedelta(hours=1)]) == f"{INTERVAL} of 1h"


# -- late data -------------------------------------------------------------------------------------------


def test_a_version_read_after_the_firing_is_late():
    assert is_late(Seen(slices=(day_slice(AFTER),), last_version_read_at=NOW), fired_at=NOW - timedelta(seconds=1))


def test_a_version_read_before_the_firing_is_not_late():
    assert not is_late(Seen(slices=(day_slice(AFTER),), last_version_read_at=NOW), fired_at=NOW)


def test_an_event_of_the_period_sealed_after_the_firing_is_late():
    seen = Seen(events=events(last_sealed_read_at=NOW))

    assert is_late(seen, fired_at=NOW - timedelta(seconds=1))


def test_nothing_sealed_is_not_late():
    assert not is_late(Seen(), fired_at=NOW)


@pytest.mark.parametrize(
    ("choices", "firing", "moved"),
    [
        (["run-again"], 1, ("late", 2)),
        (["run-again"], 2, ("fired", 2)),
        (["warn"], 1, ("warned", 1)),
        (["ignore"], 1, ("ignored", 1)),
        (["ignore", "warn"], 1, ("warned", 1)),
        (["warn", "run-again"], 1, ("late", 2)),
    ],
    ids=["run-again", "never-a-third-time", "warn", "ignore", "warn-over-ignore", "run-again-over-warn"],
)
def test_late_data_does_what_the_late_datasets_say(choices: list[str], firing: int, moved: tuple[str, int]):
    assert late_move(choices, firing) == moved
