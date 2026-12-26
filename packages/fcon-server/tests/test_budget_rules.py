"""The budget rules, without a database (call-budgets design decisions 4, 5 and 7).

What a priority may take of a limit, how big a block is, which windows lack room for it, how long
it lasts, and when a call or a read could never fit.
"""

import pytest

from fcon_server.budgets.rules import (
    PARKED_LENGTHS,
    Limits,
    Used,
    block_lasts_s,
    block_size,
    calls_per,
    counted_lengths,
    full_windows,
    leaves_nothing_for_normal,
    longest_allowance,
    never_fits,
    room_left,
    smallest_allowance,
)


def test_high_priority_may_take_a_whole_limit():
    assert Limits(per_day=10, reserved_percent=30).allowed("day", "high") == 10


def test_normal_priority_stops_short_of_the_reserved_share_rounded_up():
    assert Limits(per_day=10, reserved_percent=25).allowed("day", "normal") == 7


def test_a_window_without_a_limit_allows_any_number():
    assert Limits(per_day=10).allowed("second", "normal") is None


def test_the_limited_windows_come_shortest_first():
    assert Limits(per_day=100, per_second=3, per_hour=50).limited() == (("second", 3), ("hour", 50), ("day", 100))


def test_a_take_counts_each_limited_window_and_the_day():
    assert counted_lengths(Limits(per_minute=10)) == ("minute", "day")


@pytest.mark.parametrize(
    ("want", "cost", "limits", "size"),
    [
        (80, 1, Limits(), 50),
        (5, 1, Limits(), 5),
        (5, 20, Limits(), 20),
        (50, 1, Limits(per_minute=200, per_day=30), 3),
        (50, 1, Limits(per_second=4), 1),
        (50, 3, Limits(per_second=10), 3),
    ],
    ids=[
        "at-most-50",
        "as-wanted",
        "raised-to-the-cost",
        "a-tenth-of-the-smallest",
        "at-least-one",
        "at-least-the-cost",
    ],
)
def test_a_block_is_what_was_wanted_within_its_bounds(want: int, cost: int, limits: Limits, size: int):
    assert block_size(limits, want=want, cost=cost) == size


def test_a_window_without_room_for_the_block_is_full():
    limits = Limits(per_second=3, per_day=5)

    assert full_windows(limits, "high", {"second": Used(0, 0), "day": Used(5, 5)}, calls=1) == ("day",)


def test_a_window_with_room_for_the_whole_block_is_not_full():
    limits = Limits(per_second=3, per_day=5)

    assert full_windows(limits, "high", {"second": Used(2, 2), "day": Used(4, 4)}, calls=1) == ()


def test_normal_priority_finds_a_window_full_at_its_share():
    limits = Limits(per_day=10, reserved_percent=30)

    assert full_windows(limits, "normal", {"day": Used(7, 7)}, calls=1) == ("day",)


@pytest.mark.parametrize(
    ("used", "left"),
    [
        (Used(), 90),
        (Used(in_all=90, by_its_sort=90), 0),  # its own part is used up: the last tenth is the other sort's
        (Used(in_all=90, by_its_sort=0), 10),  # the other sort used all it may: the last tenth is this one's
        (Used(in_all=100, by_its_sort=40), 0),
    ],
    ids=["nothing-used", "its-own-part-used", "the-others-part-used", "all-used"],
)
def test_urgent_and_scheduled_work_each_leave_the_other_a_tenth(used: Used, left: int):
    assert room_left(Limits(per_day=100, kept_percent=10), "high", {"day": used}) == left


def test_the_kept_share_comes_after_the_reserve():
    limits = Limits(per_day=100, reserved_percent=30, kept_percent=10)

    assert (limits.allowed("day", "normal"), limits.allowed("day", "high")) == (60, 90)


@pytest.mark.parametrize(
    "limits", [Limits(per_day=9, kept_percent=10), Limits(per_day=10, reserved_percent=90, kept_percent=10)]
)
def test_a_kept_share_never_takes_a_windows_last_call(limits: Limits):
    assert limits.allowed("day", "normal") == limits.allowed_in_all("day", "normal")


def test_a_call_over_its_sorts_part_never_fits_and_says_why():
    reason = never_fits(Limits(per_day=100, kept_percent=10), "shop-api", "high", cost=95)

    assert reason == (
        "one call counts as 95 and shop-api allows 90 a day, "
        "the rest kept so urgent and scheduled work can't stop each other"
    )


def test_a_window_without_a_limit_is_never_full():
    assert full_windows(Limits(), "normal", {"day": Used(1_000_000, 1_000_000)}, calls=50) == ()


def test_a_block_lasts_at_most_10_seconds_at_any_priority():
    """Adversarial round 2, L1-3: else a high block taken before a limit was set outlives it, for up to a day."""
    assert block_lasts_s(to_shortest_end_s=55.0) == 10.0


def test_a_block_ends_with_a_window_that_ends_sooner():
    assert block_lasts_s(to_shortest_end_s=0.4) == 0.4


def test_one_call_counted_over_the_shortest_limit_never_fits():
    assert never_fits(Limits(per_second=10), "shop-api", "high", cost=20) == (
        "one call counts as 20 and shop-api allows 10 a second"
    )


def test_one_call_over_normal_prioritys_share_never_fits_at_normal_priority():
    assert never_fits(Limits(per_minute=10, reserved_percent=50), "shop-api", "normal", cost=6) == (
        "one call counts as 6 and shop-api allows 5 a minute at normal priority"
    )


def test_one_call_within_every_limit_fits():
    assert never_fits(Limits(per_second=10, per_day=100), "shop-api", "normal", cost=10) is None


def test_a_reserve_that_leaves_no_call_for_normal_priority_says_so():
    assert leaves_nothing_for_normal(Limits(per_second=1, per_day=100, reserved_percent=10)) == (
        "1 a second with 10% reserved leaves no calls for normal-priority work"
    )


@pytest.mark.parametrize(
    "limits",
    [Limits(per_second=10, reserved_percent=10), Limits(per_second=1), Limits(reserved_percent=90)],
    ids=["some-left", "no-reserve", "no-limit"],
)
def test_a_reserve_that_leaves_calls_for_normal_priority_is_fine(limits: Limits):
    assert leaves_nothing_for_normal(limits) is None


# -- a batch planned to fit a window (design decision 9) -----------------------------


def test_the_smallest_allowance_is_the_fewest_calls_any_limited_window_allows():
    assert smallest_allowance(Limits(per_hour=1000, per_day=3000), "high") == (1000, "hour")


def test_the_smallest_allowance_at_normal_priority_leaves_the_reserve_out():
    assert smallest_allowance(Limits(per_hour=1000, reserved_percent=20), "normal") == (800, "hour")


def test_a_shorter_windows_limit_can_be_the_smallest_allowance_or_not():
    assert smallest_allowance(Limits(per_second=10, per_day=5), "high") == (5, "day")
    assert smallest_allowance(Limits(per_second=10, per_day=500), "high") == (10, "second")


def test_a_budget_without_limits_has_no_smallest_allowance():
    assert smallest_allowance(Limits(), "normal") is None


def test_calls_over_a_window_read_as_people_say_them():
    assert (calls_per(1000, "hour"), calls_per(1, "day")) == ("1,000 calls per hour", "1 call per day")


def test_limits_only_a_second_long_give_no_most_for_work_that_parks():
    """A wait of a second is waited in place, never parked, so no parked window bounds the work."""
    assert longest_allowance(Limits(per_second=5), "normal", PARKED_LENGTHS) is None
