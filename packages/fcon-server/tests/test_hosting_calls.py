"""A budgeted task's calls from the supervisor's side: each ask answered, the task's block kept, what it did not spend given back.

The budget service is a stand-in here (`fcon_server.budgets` has its own tests, on a real
Postgres): these tests pin the answers the host gets, the checks on what it asks, and the
calls given back when a block is replaced or the task ends (call-budgets, design decisions 5 to 7).
"""

from datetime import UTC, datetime

import pytest
from server_kit import BudgetService as Service

from fcon_sdk.boundary.frames import ProtocolError
from fcon_sdk.values import JsonValue
from fcon_server.budgets import Block, Granted, MustWait, NeverFits
from fcon_server.hosting.calls import Calls, cursor_key

MIDNIGHT = datetime(2026, 12, 22, tzinfo=UTC)
TODAY = datetime(2026, 12, 21, tzinfo=UTC)


def a_block(calls: int, lasts_s: float = 10.0) -> Block:
    return Block("shop-api", calls, (("day", TODAY),), MIDNIGHT, lasts_s)


def ask(want: int = 50, cost: int = 1, calls: int = 0) -> dict[str, JsonValue]:
    return {"type": "calls", "want": want, "cost": cost, "calls": calls}


class TestAnswers:
    def test_a_granted_block_is_answered_with_its_calls_and_their_seconds_and_kept(self) -> None:
        service = Service([Granted(a_block(10, 9.5))])
        calls = Calls(service)

        assert calls.answer(ask(cost=3)) == {"granted": 10, "for_s": 9.5}
        assert service.taken == [(50, 3)]
        assert calls.block == a_block(10, 9.5)

    def test_a_want_over_fifty_is_taken_as_fifty_with_its_cost(self) -> None:
        service = Service([Granted(a_block(80))])

        Calls(service).answer(ask(want=80, cost=80))

        assert service.taken == [(50, 80)]

    def test_a_full_window_is_answered_wait_with_the_budget_and_its_end_in_utc(self) -> None:
        service = Service([MustWait("shop-api", MIDNIGHT)])
        calls = Calls(service)

        assert calls.answer(ask()) == {"wait": "shop-api", "until": "2026-12-22T00:00:00+00:00"}
        assert calls.waited == MustWait("shop-api", MIDNIGHT)

    def test_a_call_that_never_fits_is_answered_never_with_the_reason(self) -> None:
        reason = "one call counts as 20 and shop-api allows 10 a second"
        service = Service([NeverFits("shop-api", reason)])

        assert Calls(service).answer(ask(cost=20)) == {"never": reason}


class TestWorkThatCouldNeverFinish:
    """The owner, 23-Dec-2026: nothing replays for ever. Work spending more since its last progress than a window allows fails."""

    REASON = "never fits budget shop-api (3 calls per day): raise the limit or retry"

    def wait(self, window_start: datetime = TODAY) -> MustWait:
        return MustWait("shop-api", MIDNIGHT, "day", most_calls=3, most_window="day", most_window_start=window_start)

    def test_a_wait_after_spending_a_whole_window_since_its_last_progress_is_answered_never(self) -> None:
        calls = Calls(Service([Granted(a_block(3)), self.wait()]))
        calls.answer(ask())

        assert calls.answer(ask(calls=3)) == {"never": self.REASON}

    def test_a_checks_batch_a_whole_window_cannot_pay_for_says_to_lower_the_fetch_batch_size(self) -> None:
        """Newest-version-wins, design decision 7: a complete read's checks fetch in batches of `fetch-batch-size`."""
        calls = Calls(Service([Granted(a_block(3)), self.wait()]))
        calls.batch = 500
        calls.answer(ask())

        assert calls.answer(ask(calls=3)) == {
            "never": "a batch of 500 needs more calls than budget shop-api allows in a window: raise the limit,"
            " or lower `fetch-batch-size`"
        }

    def test_a_wait_with_room_for_the_work_in_a_whole_window_stays_a_wait(self) -> None:
        calls = Calls(Service([Granted(a_block(3)), self.wait()]))
        calls.answer(ask())

        assert calls.answer(ask(calls=2)) == {"wait": "shop-api", "until": "2026-12-22T00:00:00+00:00"}

    def test_calls_spent_in_an_earlier_window_than_the_one_full_now_stay_a_wait(self) -> None:
        """Adversarial round 5, L1-4: calls that spread over two windows may fit after a wait; the waits count stops the rest."""
        calls = Calls(Service([Granted(a_block(3)), self.wait(window_start=MIDNIGHT)]))
        calls.answer(ask())

        assert "wait" in calls.answer(ask(calls=3))

    def test_calls_spent_before_the_last_progress_count_for_nothing(self) -> None:
        calls = Calls(Service([Granted(a_block(3)), self.wait()]))
        calls.answer(ask())
        calls.count(3)  # reported with the block the host wrote
        calls.progressed()

        assert "wait" in calls.answer(ask(calls=0))


class TestAReportOfCallsSpent:
    def test_a_count_reported_wrong_gives_nothing_back(self) -> None:
        """Adversarial round 1, L1-8: calls spent but not reported must never be given back for another worker."""
        service = Service([Granted(a_block(10))])
        calls = Calls(service)
        calls.answer(ask())

        calls.settle_reported(None)

        assert (service.given_back, calls.block) == ([], None)

    def test_a_count_reported_gives_back_what_was_not_spent(self) -> None:
        service = Service([Granted(a_block(10))])
        calls = Calls(service)
        calls.answer(ask())

        calls.settle_reported(4)

        assert [unused for _, unused in service.given_back] == [6]


class TestAMalformedReport:
    def test_a_count_reported_wrong_with_a_block_gives_nothing_back_at_the_end(self) -> None:
        """Adversarial round 2, L1-2: an unknown count mid-read makes the block's spending unknown for good."""
        service = Service([Granted(a_block(10))])
        calls = Calls(service)
        calls.answer(ask())
        calls.count_reported("10")

        calls.settle_reported(0)

        assert service.given_back == []


class TestAShortWait:
    """A wait of a second or two is waited in place, so a page or a block under way is not replayed."""

    def test_a_short_wait_is_slept_through_and_the_take_tried_again(self) -> None:
        slept: list[float] = []
        service = Service([MustWait("shop-api", MIDNIGHT, "second", waits_s=0.4), Granted(a_block(3))])

        answer = Calls(service, sleep=slept.append).answer(ask())

        assert (answer, slept) == ({"granted": 3, "for_s": 10.0}, [0.4])

    def test_a_long_wait_is_answered_at_once(self) -> None:
        slept: list[float] = []
        service = Service([MustWait("shop-api", MIDNIGHT, "day", waits_s=3600.0)])

        answer = Calls(service, sleep=slept.append).answer(ask())

        assert ("wait" in answer, slept) == (True, [])

    def test_short_waits_that_keep_finding_no_room_end_as_a_wait(self) -> None:
        short = MustWait("shop-api", MIDNIGHT, "second", waits_s=0.4)
        slept: list[float] = []

        answer = Calls(Service([short] * 4), sleep=slept.append).answer(ask())

        assert ("wait" in answer, len(slept)) == (True, 3)


class TestWaitsWithoutProgress:
    """Convention 19 (adversarial round 2): a task that keeps waiting without progress is stopped, however it loses its turn."""

    REASON = (
        "made no progress through budget shop-api in 3 waits: other work takes its calls, or each try replays "
        "the same calls; raise the limit, give this work a reserved share, or retry"
    )

    def test_a_fourth_wait_without_progress_is_answered_never(self) -> None:
        calls = Calls(Service([MustWait("shop-api", MIDNIGHT)]), waits_without_progress=3)

        assert calls.answer(ask()) == {"never": self.REASON}

    def test_a_task_that_made_progress_this_time_waits_as_usual(self) -> None:
        calls = Calls(Service([MustWait("shop-api", MIDNIGHT)]), waits_without_progress=3)
        calls.progressed()

        assert "wait" in calls.answer(ask())
        assert calls.waiting().progressed is True

    def test_a_read_back_where_its_claim_started_made_no_progress(self) -> None:
        """Adversarial round 4, L1-1: a cursor cycling A, B, A replays from A for ever, so it is no progress."""
        calls = Calls(Service([MustWait("shop-api", MIDNIGHT)]), waits_without_progress=3)
        calls.progressed()
        calls.progressed(has_moved=False)

        assert calls.answer(ask()) == {"never": self.REASON}

    def test_a_read_at_a_cursor_an_earlier_claim_wrote_made_no_progress(self) -> None:
        """The owner, 23-Dec-2026 (R5-1): a cursor alternating A, B across claims replays for ever, so it is no progress."""
        calls = Calls(
            Service([MustWait("shop-api", MIDNIGHT)]), waits_without_progress=3, cursors_seen={cursor_key("B")}
        )
        calls.begin_at("A")

        calls.progressed(has_moved=calls.wrote_cursor("B"))

        assert calls.answer(ask()) == {"never": self.REASON}

    def test_a_wait_names_the_cursors_its_claim_was_at_for_the_next_claims_to_know(self) -> None:
        calls = Calls(Service([MustWait("shop-api", MIDNIGHT)]))
        calls.begin_at("A")
        calls.progressed(has_moved=calls.wrote_cursor("C"))
        calls.answer(ask())

        assert set(calls.waiting().cursors) == {cursor_key("A"), cursor_key("C")}

    def test_an_early_wake_in_the_window_of_its_last_wait_is_that_same_wait(self) -> None:
        """Adversarial round 4, L1-4: calls given back woke it before its window ended; it is not a fourth wait."""
        calls = Calls(Service([MustWait("shop-api", MIDNIGHT)]), waits_without_progress=3, waited_until=MIDNIGHT)

        assert "wait" in calls.answer(ask())

    def test_a_wait_says_whether_the_task_made_progress_since_it_was_claimed(self) -> None:
        calls = Calls(Service([MustWait("shop-api", MIDNIGHT)]), waits_without_progress=1)
        calls.answer(ask())

        assert calls.waiting().progressed is False


class TestTheCostCeiling:
    def test_a_call_costing_more_than_a_million_is_asked_for_like_any_other(self) -> None:
        """Adversarial round 2, L2-14: a limit may be up to a billion calls, so a call may cost as much."""
        service = Service([Granted(a_block(2_000_000))])

        assert Calls(service).answer(ask(want=2_000_000, cost=2_000_000))["granted"] == 2_000_000


class TestGivingBack:
    def test_asking_again_gives_back_what_the_block_did_not_spend(self) -> None:
        first, second = a_block(10), a_block(10)
        service = Service([Granted(first), Granted(second)])
        calls = Calls(service)
        calls.answer(ask())
        calls.count(3)  # reported with a block

        calls.answer(ask(calls=4))

        assert service.given_back == [(first, 3)]
        assert calls.block == second

    def test_the_end_gives_back_what_the_last_block_did_not_spend(self) -> None:
        block = a_block(10)
        service = Service([Granted(block)])
        calls = Calls(service)
        calls.answer(ask())

        calls.settle(6)

        assert service.given_back == [(block, 4)]
        assert calls.block is None

    def test_a_block_spent_whole_gives_nothing_back(self) -> None:
        service = Service([Granted(a_block(10))])
        calls = Calls(service)
        calls.answer(ask())

        calls.settle(10)

        assert service.given_back == []

    def test_a_task_that_never_held_a_block_gives_nothing_back(self) -> None:
        service = Service()

        Calls(service).settle(0)

        assert service.given_back == []

    def test_dropping_the_block_gives_nothing_back_since_its_calls_spent_are_not_known(self) -> None:
        service = Service([Granted(a_block(10))])
        calls = Calls(service)
        calls.answer(ask())

        calls.drop()
        calls.settle(0)

        assert (service.given_back, calls.block) == ([], None)


class TestWhatAHostMayAsk:
    @pytest.mark.parametrize(
        "asked",
        [
            {"want": "50", "cost": 1, "calls": 0},
            {"want": -1, "cost": 1, "calls": 0},
            {"want": True, "cost": 1, "calls": 0},
            {"want": 2.5, "cost": 1, "calls": 0},
            {"want": 50, "calls": 0},
            {"want": 50, "cost": 0, "calls": 0},
            {"want": 50, "cost": 51, "calls": 0},
            {"want": 2_000_000_000, "cost": 2_000_000_000, "calls": 0},
            {"want": 50, "cost": 1},
            {"want": 50, "cost": 1, "calls": -2},
            {"want": 0, "calls": 0},
            {"want": 0, "cost": 1, "calls": 0},
        ],
    )
    def test_an_ask_spelled_wrong_breaks_the_protocol(self, asked: dict[str, JsonValue]) -> None:
        with pytest.raises(ProtocolError, match="a calls ask"):
            Calls(Service()).answer({"type": "calls", **asked})

    def test_ending_waiting_without_a_wait_answered_breaks_the_protocol(self) -> None:
        with pytest.raises(ProtocolError, match="ended waiting for a budget it was never told to wait for"):
            Calls(Service()).waiting()

    def test_ending_waiting_gives_the_wait_the_supervisor_answered(self) -> None:
        calls = Calls(Service([MustWait("shop-api", MIDNIGHT)]))
        calls.answer(ask())

        assert calls.waiting() == MustWait("shop-api", MIDNIGHT)
