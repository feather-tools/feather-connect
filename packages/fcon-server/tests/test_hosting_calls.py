"""A budgeted task's calls from the supervisor's side: each ask answered, the task's block kept, what it did not spend given back.

The budget service is a stand-in here (`fcon_server.budgets` has its own tests, on a real
Postgres): these tests pin the answers the host gets, the checks on what it asks, and the
calls given back when a block is replaced or the task ends (call-budgets, design decisions 5 to 7).
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest

from fcon_sdk.boundary.frames import ProtocolError
from fcon_sdk.values import JsonValue
from fcon_server.budgets import Block, Granted, MustWait, NeverFits
from fcon_server.hosting.calls import Calls

MIDNIGHT = datetime(2026, 12, 22, tzinfo=UTC)
TODAY = datetime(2026, 12, 21, tzinfo=UTC)


def a_block(calls: int, lasts_s: float = 10.0) -> Block:
    return Block("shop-api", calls, (("day", TODAY),), MIDNIGHT, lasts_s)


@dataclass
class Service:
    """The budget service as one task uses it, answering each take as it is told, keeping what it was asked."""

    takes: list[Granted | MustWait | NeverFits] = field(default_factory=list[Granted | MustWait | NeverFits])
    refused_estimate: NeverFits | None = None
    budget: str = "shop-api"
    taken: list[tuple[int, int]] = field(default_factory=list[tuple[int, int]])
    given_back: list[tuple[Block, int]] = field(default_factory=list[tuple[Block, int]])
    estimates: list[int] = field(default_factory=list[int])

    def take(self, want: int, cost: int) -> Granted | MustWait | NeverFits:
        self.taken.append((want, cost))
        return self.takes.pop(0)

    def give_back(self, block: Block, unused: int) -> None:
        self.given_back.append((block, unused))

    def estimate_fits(self, estimate: int) -> NeverFits | None:
        self.estimates.append(estimate)
        return self.refused_estimate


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

    def test_an_estimate_that_fits_is_granted_no_calls(self) -> None:
        service = Service()

        answer = Calls(service).answer({"type": "calls", "want": 0, "calls": 0, "estimate": 120})

        assert answer == {"granted": 0, "for_s": 0.0}
        assert (service.estimates, service.taken) == ([120], [])

    def test_an_estimate_that_never_fits_is_answered_never(self) -> None:
        reason = "the read needs 500 calls and shop-api allows 100 a day"
        service = Service(refused_estimate=NeverFits("shop-api", reason))

        assert Calls(service).answer({"type": "calls", "want": 0, "calls": 0, "estimate": 500}) == {"never": reason}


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
            {"want": 2_000_000, "cost": 2_000_000, "calls": 0},
            {"want": 50, "cost": 1},
            {"want": 50, "cost": 1, "calls": -2},
            {"want": 50, "cost": 1, "calls": 0, "estimate": 10},
            {"want": 0, "calls": 0},
            {"want": 0, "calls": 0, "estimate": -1},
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
