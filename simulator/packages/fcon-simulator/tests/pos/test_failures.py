"""Tests of the failures a program meets, told in the POS's words (design decisions 1 and 7).

Each common call fault of the kit answered in the POS's format, the common call limit as the POS's
per-minute one, and the POS's own daily limit, saying to try again at midnight UTC on the kit's
clock. Spec: pos-simulator, "The daily call limit", "Failures told in the POS's words".
"""

import pytest
from pos_calls import Clock, Program

from fcon_simulator.kit import COMMON_SCENARIOS, Setting, SystemState
from fcon_simulator.pos import system

DAILY_LIMIT = {"code": 45, "message": "You have reached the daily limit of API calls."}
SECONDS_TO_MIDNIGHT = 52_200  # from STARTED_AT, 2027-01-04 09:30 UTC, to 2027-01-05 00:00 UTC


@pytest.mark.parametrize(
    ("scenario", "status", "body"),
    [
        ("refused-call", 403, {"code": 9403, "message": "You do not have permission to perform this operation."}),
        ("failed-call", 500, {"code": 9500, "message": "An internal error occurred. Please try again later."}),
        ("call-limit-reached", 429, {"code": 44, "message": "You have made too many requests per minute."}),
        ("sign-in-expired", 401, {"code": 57, "message": "You are not authorized to perform this operation."}),
        ("sign-in-refused", 401, {"code": 57, "message": "You are not authorized to perform this operation."}),
    ],
)
def test_a_common_call_fault_is_told_in_pos_words(
    signed_in: Program, pos: SystemState, scenario: str, status: int, body: dict[str, object]
):
    pos.set_scenario(scenario, Setting(on=True))

    answer = signed_in.invoices()

    assert (answer.status_code, answer.json()) == (status, body)


def test_the_common_call_limit_is_pos_per_minute_one_saying_when_to_try_again(signed_in: Program, pos: SystemState):
    pos.set_scenario("call-limit-reached", Setting(on=True))

    assert signed_in.invoices().headers["Retry-After"] == "60"


def test_pos_1_answers_only_common_scenarios_of_the_kit():
    common = {scenario.name for scenario in COMMON_SCENARIOS}

    assert set(system().answers) <= common


def test_while_the_daily_limit_is_reached_a_read_is_told_to_try_again_at_midnight_utc(
    signed_in: Program, pos: SystemState
):
    pos.set_scenario("day-limit-reached", Setting(on=True))

    answer = signed_in.invoices()

    assert (answer.status_code, answer.json(), answer.headers["Retry-After"]) == (
        429,
        DAILY_LIMIT,
        str(SECONDS_TO_MIDNIGHT),
    )


def test_the_seconds_to_midnight_are_rounded_up(signed_in: Program, pos: SystemState, clock: Clock):
    clock.advance(0.5)
    pos.set_scenario("day-limit-reached", Setting(on=True))

    assert signed_in.invoices().headers["Retry-After"] == str(SECONDS_TO_MIDNIGHT)


def test_while_the_daily_limit_is_reached_an_item_call_is_refused(signed_in: Program, pos: SystemState):
    pos.set_scenario("day-limit-reached", Setting(on=True))

    answer = signed_in.call("POST", "items", body={"name": "Masala tea", "sku": "TEA-001", "rate": 120.0})

    assert (answer.status_code, answer.json()) == (429, DAILY_LIMIT)


def test_the_daily_limit_leaves_the_token_address_answered(program: Program, pos: SystemState):
    pos.set_scenario("day-limit-reached", Setting(on=True))

    assert program.ask_for_token().status_code == 200


def test_pos_daily_limit_scenario_is_listed_with_its_label(pos: SystemState):
    labels = {scenario.name: scenario.label for scenario in pos.scenarios}

    assert labels["day-limit-reached"] == "Daily limit reached"
