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
    Check,
    EventsSeen,
    Outcome,
    Period,
    Seen,
    SliceSeen,
    Standing,
    Waited,
    assessed,
    decide,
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


def test_a_row_of_a_table_read_by_change_stamp_waits_for_its_own_read_not_another_rows():
    by_row = Waited("shop.orders", "cursor", look_back=timedelta(hours=1), read_per_slice=True)
    seen = Seen(slices=(SliceSeen("13", None, None, DURING),), dataset_last_read_at=DAY.ends_at + timedelta(hours=1))

    assert not is_read_through(by_row, seen, DAY, NOW)


def test_a_row_of_a_table_read_by_change_stamp_is_read_through_once_its_own_read_started_after_the_look_back():
    by_row = Waited("shop.orders", "cursor", look_back=timedelta(hours=1), read_per_slice=True)
    seen = Seen(slices=(SliceSeen("13", None, None, DAY.ends_at + timedelta(hours=1)),), dataset_last_read_at=DURING)

    assert is_read_through(by_row, seen, DAY, NOW)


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


@pytest.mark.parametrize("waited", [ORDERS, BY_STAMP, PUSHED], ids=["whole", "by-change-stamp", "pushed"])
def test_a_dataset_whose_source_closed_through_the_periods_end_is_read_through(waited: Waited):
    seen = Seen(slices=(day_slice(DURING),), dataset_last_read_at=DURING, closed_through=DAY.ends_at)

    assert is_read_through(waited, seen, DAY, DURING)


def test_pushed_data_closed_through_the_periods_end_waits_while_an_event_of_it_is_open():
    seen = Seen(events=events(open=1), closed_through=DAY.ends_at)

    assert not is_read_through(PUSHED, seen, DAY, NOW)


def test_pushed_data_closed_through_the_periods_end_needs_no_quiet_time():
    seen = Seen(events=events(last_stored_at=NOW), closed_through=DAY.ends_at)

    assert is_read_through(PUSHED, seen, DAY, NOW, quiet=timedelta(hours=1))


def test_a_dataset_whose_source_closed_through_noon_is_not_read_through_the_day():
    seen = Seen(slices=(day_slice(DURING),), closed_through=DAY.starts_at + timedelta(hours=12))

    assert not is_read_through(ORDERS, seen, DAY, NOW)


def test_a_closed_dataset_named_with_a_route_is_not_through_while_a_delivery_to_it_is_open():
    seen = Seen(slices=(day_slice(DURING),), deliveries_open=True, closed_through=DAY.ends_at)

    assert not is_read_through(DELIVERED, seen, DAY, NOW)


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


# -- a period's next state ------------------------------------------------------------------------------

THROUGH = Check(waiting=(), is_on=True)
HELD = f"{INTERVAL} of 1h"


def test_a_new_period_with_a_dataset_not_through_waits_for_it():
    assert decide(Standing(), Check(waiting=("shop.orders",), is_on=True)) == Outcome("waiting", ("shop.orders",))


def test_a_period_with_its_data_in_fires():
    assert decide(Standing("waiting", waiting_for=("shop.orders",)), THROUGH) == Outcome("fired", (), fires=True)


def test_a_closed_period_fires():
    assert decide(Standing("waiting", is_closed=True), Check(waiting=("shop.orders",), is_on=True)).fires


def test_a_closed_period_still_waits_for_what_closing_does_not_waive():
    blocked = Check(waiting=(), is_on=True, blocking=("shop 13 to be a row",))

    assert decide(Standing("waiting", is_closed=True), blocked) == Outcome("waiting", ("shop 13 to be a row",))


def test_a_ready_period_held_by_the_interval_stays_ready_saying_so():
    assert decide(Standing(), Check(waiting=(), is_on=True, held=HELD)) == Outcome("ready", (HELD,))


def test_a_period_of_a_switched_off_flow_waits():
    assert decide(Standing("ready"), Check(waiting=(), is_on=False)) == Outcome("waiting", (SWITCHED_OFF,))


def test_a_fired_period_with_no_late_data_stays_as_it_is():
    fired = Standing("fired", firing=1, tries=1)

    assert decide(fired, THROUGH) == Outcome("fired", (), firing=1, tries=1)


def test_a_fired_period_whose_run_failed_is_ready_again_with_one_more_try():
    assert decide(Standing("fired", run_ended_badly=True), THROUGH) == Outcome("ready", (), tries=1)


def test_a_fired_period_with_late_data_to_run_again_is_late_at_firing_two():
    late = Check(waiting=(), is_on=True, late_choices=("run-again",))

    assert decide(Standing("fired"), late) == Outcome("late", (), firing=2)


def test_a_fired_period_with_late_data_to_warn_about_is_warned():
    assert decide(Standing("fired"), Check(waiting=(), is_on=True, late_choices=("warn",))).state == "warned"


@pytest.mark.parametrize("choice", ["run-again", "warn", "ignore"])
def test_a_fired_period_whose_run_is_still_going_leaves_its_late_data_for_later(choice: str):
    """Its run may still fail, and then it fires again (review D17)."""
    late = Check(waiting=(), is_on=True, late_choices=(choice,))

    assert decide(Standing("fired", run_going=True), late) == Outcome("fired", ())


def test_a_late_period_with_its_data_in_fires_once_more():
    assert decide(Standing("late", firing=2), THROUGH) == Outcome("fired", (), firing=2, fires=True)


def test_a_late_period_waits_for_what_is_not_through_before_firing_once_more():
    """Its late data may not have reached the route the flow waits for yet (adversarial A5)."""
    assert decide(Standing("late", firing=2), Check(waiting=("x",), is_on=True)) == Outcome("late", ("x",), firing=2)


def test_a_closed_late_period_fires_once_more_whatever_its_data():
    late = Standing("late", is_closed=True, firing=2)

    assert decide(late, Check(waiting=("x",), is_on=True)) == Outcome("fired", (), firing=2, fires=True)


def test_a_late_period_of_a_switched_off_flow_stays_late():
    assert decide(Standing("late", firing=2), Check(waiting=(), is_on=False)) == Outcome(
        "late", (SWITCHED_OFF,), firing=2
    )


def test_a_late_period_held_by_the_interval_stays_late_saying_so():
    assert decide(Standing("late", firing=2), Check(waiting=(), is_on=True, held=HELD)) == Outcome(
        "late", (HELD,), firing=2
    )


@pytest.mark.parametrize("state", ["warned", "ignored"])
def test_a_period_whose_late_data_was_handled_stays_as_it_is(state: str):
    assert decide(Standing(state), Check(waiting=(), is_on=True, late_choices=("run-again",))) == Outcome(state, ())
