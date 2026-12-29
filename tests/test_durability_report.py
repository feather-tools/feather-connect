"""`scripts/durability_report.py`: what a durability run counts, from what it wrote down (R6.1, Q-04, #47)."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

import durability_report
import pytest
from durability_report import Change, Decision, Failure, Record, Shop
from outside_systems import Effect

EMPTY = Shop((), (), {}, {}, ())


def _change(key: str, version: int, at: float, price: int = 100) -> Change:
    return Change("webhook", key, version, at, price)


def _effect(key: str, version: int | None, at: float) -> Effect:
    return Effect("orders", key, "delete" if version is None else "upsert", version, 1, at)


def _shop(
    changes: Sequence[Change],
    effects: Sequence[Effect],
    arrived: Mapping[str, Mapping[str, Any]] | None = None,
    sent: int | None = None,
) -> Shop:
    """A system that ends with the newest change of each order; the warehouse holds the same, unless said."""
    has = {each.key: {"id": each.key, "version": each.version} for each in changes}
    return Shop(
        changes, effects, has, has if arrived is None else arrived, [(0.0, len(effects) if sent is None else sent)]
    )


def _record(webhook: Shop, **more: Any) -> Record:
    shops = {"webhook": webhook, "poll": EMPTY, "comparison": EMPTY}
    return replace(Record(7, 60, shops, (), (), {}), **more)


def _counts(record: Record) -> dict[str, int]:
    return {each.name: each.count for each in durability_report.judged(record).counts}


GOOD = _shop([_change("1", 1, 10), _change("1", 2, 20)], [_effect("1", 1, 11), _effect("1", 2, 21)])


def test_a_run_where_everything_arrived_once_passes():
    report = durability_report.judged(_record(GOOD))

    assert report.passed
    assert {each.name for each in report.counts if each.must_be_0} == {
        "Lost",
        "Doubled",
        "Sent without approval",
        "Backwards",
        "Stuck",
    }


def test_an_order_whose_newest_change_never_arrived_is_lost():
    shop = replace(GOOD, arrived={"1": {"id": "1", "version": 1}})

    report = durability_report.judged(_record(shop))

    assert not report.passed
    assert report.counts[0] == durability_report.Count("Lost", 1, must_be_0=True, examples=("webhook order 1",))


def test_a_removed_order_still_at_the_warehouse_is_lost():
    shop = replace(GOOD, has={})

    assert durability_report.lost(shop) == ["1"]


def test_a_change_that_took_effect_twice_is_doubled():
    shop = replace(GOOD, effects=[*GOOD.effects, _effect("1", 2, 30)])

    assert _counts(_record(shop))["Doubled"] == 1


def test_a_first_copy_sent_again_later_is_doubled_though_the_copy_is_not_measured():
    shop = _shop([_change("1", 1, 10)], [_effect("1", 1, 11), _effect("1", 1, 200)])

    report = durability_report.judged(_record(shop, measured_from=100))

    counts = {each.name: each.count for each in report.counts}
    assert (counts["Doubled"], counts["Changes made"], counts["Arrived"]) == (1, 0, 1)


def test_an_older_change_after_a_newer_one_is_backwards():
    shop = replace(GOOD, effects=[_effect("1", 2, 21), _effect("1", 1, 22)])

    assert _counts(_record(shop))["Backwards"] == 1


def test_work_left_is_stuck_and_named():
    report = durability_report.judged(_record(GOOD, work_left={"tasks failed": 2, "events waiting": 1}))

    assert not report.passed
    assert next(each for each in report.counts if each.name == "Stuck").count == 3
    assert "2 tasks failed; 1 events waiting" in durability_report.format_report(report)


def test_what_was_skipped_sent_again_and_retried_is_counted():
    changes = [_change("1", 1, 10), _change("1", 2, 11), _change("1", 3, 12)]
    shop = _shop(changes, [_effect("1", 3, 20)], sent=2)

    counts = _counts(_record(shop, tries=[2, 5], given_up=1))

    assert (counts["Changes made"], counts["Arrived"], counts["Skipped for a newer one"]) == (3, 1, 2)
    assert (counts["Sent again"], counts["Retried"], counts["Polls and comparisons given up, done by the next"]) == (
        1,
        2,
        1,
    )


# Approvals

DOUBLED_PRICE = [_change("1", 1, 10), _change("1", 2, 20, price=200)]
ARRIVED = [_effect("1", 1, 11), _effect("1", 2, 40)]


@pytest.mark.parametrize(
    ("decisions", "expected"),
    [
        ([Decision(frozenset({"1"}), 30, is_approved=True)], 0),
        ([], 1),
        ([Decision(frozenset({"1"}), 30, is_approved=False)], 1),
        ([Decision(frozenset({"2"}), 30, is_approved=True)], 1),
        ([Decision(frozenset({"1"}), 45, is_approved=True)], 1),  # only after it arrived
        ([Decision(frozenset({"1"}), 5, is_approved=True)], 1),  # an earlier price's approval, not this one's
    ],
)
def test_a_big_price_needs_its_own_approval(decisions: list[Decision], expected: int):
    assert _counts(_record(_shop(DOUBLED_PRICE, ARRIVED), decisions=decisions))["Sent without approval"] == expected


def test_a_big_price_that_stays_needs_no_second_approval():
    shop = _shop([*DOUBLED_PRICE, _change("1", 3, 50, price=200)], [*ARRIVED, _effect("1", 3, 51)])

    found = durability_report.unapproved(shop, [Decision(frozenset({"1"}), 30, is_approved=True)], 200)

    assert found == []


def test_a_big_price_after_a_small_one_needs_a_new_approval():
    changes = [*DOUBLED_PRICE, _change("1", 3, 50), _change("1", 4, 60, price=200)]
    effects = [*ARRIVED, _effect("1", None, 45), _effect("1", 3, 51), _effect("1", 4, 61)]

    found = durability_report.unapproved(
        _shop(changes, effects), [Decision(frozenset({"1"}), 30, is_approved=True)], 200
    )

    assert [each.version for each in found] == [4]


# Times


def test_the_usual_delay_leaves_out_what_a_failure_held_up():
    changes = [_change("1", 1, 10), _change("2", 2, 100), _change("3", 3, 130)]
    effects = [_effect("1", 1, 12), _effect("2", 2, 160), _effect("3", 3, 131)]
    failures = [Failure("a worker killed", 105, 120)]

    usual, recovery = durability_report.times(_shop(changes, effects), failures, 200)

    assert usual == [2, 1]
    assert recovery == [55]


def test_a_change_arrives_with_a_newer_one_in_its_place():
    shop = _shop([_change("1", 1, 10), _change("1", 2, 11)], [_effect("1", None, 12), _effect("1", 2, 20)])

    assert durability_report.arrivals(shop) == {("1", 1): 20, ("1", 2): 20}


def test_a_change_that_never_arrived_has_no_time():
    shop = _shop([_change("1", 1, 10), _change("1", 2, 20)], [_effect("1", 1, 12)])

    assert durability_report.arrivals(shop) == {("1", 1): 12}


def test_what_waits_for_a_person_is_no_delay_of_the_hub():
    changes = [_change("1", 1, 10, price=200), _change("1", 2, 11), _change("1", 3, 100)]
    effects = [_effect("1", 1, 90), _effect("1", 2, 91), _effect("1", 3, 102)]

    usual, _ = durability_report.times(_shop(changes, effects), [], 200)

    assert usual == [2]


def test_a_failure_that_held_up_nothing_took_no_time():
    _, recovery = durability_report.times(GOOD, [Failure("a server killed", 500, 510)], 200)

    assert recovery == [0.0]


def test_the_percentiles_of_a_hundred_times():
    assert durability_report.percentiles([float(each) for each in range(1, 101)]) == {
        "median": 50.5,
        "p95": 95.0,
        "longest": 100.0,
    }
    assert durability_report.percentiles([]) is None


# The report


def test_the_text_says_what_passed_and_what_was_left_out():
    text = durability_report.format_report(durability_report.judged(_record(GOOD)))

    assert text.startswith("Durability run of 60 minutes, seed 7: PASS\n")
    assert "Usual delay, in seconds" in text
    assert "Recovery" not in text  # nothing went wrong
    assert "#202" in text


def test_the_text_says_what_failed_with_examples():
    text = durability_report.format_report(durability_report.judged(_record(replace(GOOD, arrived={}))))

    assert text.startswith("Durability run of 60 minutes, seed 7: FAIL\n")
    assert "FAIL: must be 0  (webhook order 1)" in text


def test_the_json_holds_the_same():
    failures = [Failure("a worker killed", 5, 8)]

    report = json.loads(durability_report.report_json(durability_report.judged(_record(GOOD, failures=failures))))

    assert (report["passed"], report["seed"], report["counts"]["Lost"]) == (True, 7, 0)
    assert report["examples"] == {"Failures": ["a worker killed"]}
    assert report["recovery_s"] == {"median": 0.0, "p95": 0.0, "longest": 0.0}
