"""Tests of signing in to POS 1 with its refresh token, and its two sign-in scenarios (task 3.3).

The token desk itself is tested in test_tokens.py. Spec: pos-simulator, "Signing in with a refresh
token", "Access tokens a test makes expire", "A refresh token a test has refused".
"""

from pos_calls import Program

from fcon_simulator.kit import Setting, SystemState
from fcon_simulator.pos import system


def test_the_system_is_pos_1_at_its_own_address():
    pos = system()

    assert (pos.name, pos.title) == ("pos-1", "POS 1")


def test_the_refresh_token_gets_an_access_token_lasting_an_hour(program: Program):
    answer = program.ask_for_token(client_id="any", client_secret="any")

    assert (answer.status_code, answer.json()["expires_in"]) == (200, 3600)


def test_another_refresh_token_is_an_invalid_grant(program: Program):
    answer = program.ask_for_token(refresh_token="another")

    assert (answer.status_code, answer.json()) == (400, {"error": "invalid_grant"})


def test_no_bills_without_an_access_token(program: Program):
    answer = program.get("bills")

    assert answer.status_code == 401
    assert "bills" not in answer.json()


def test_a_new_access_token_reads_the_bills_after_a_test_expires_them(signed_in: Program, pos: SystemState):
    pos.set_scenario("access-tokens-expired", Setting(on=True))
    turned_away = signed_in.get("bills").status_code
    signed_in.sign_in()

    assert (turned_away, len(signed_in.get("bills").json()["bills"])) == (401, 5)


def test_a_refused_refresh_token_leaves_the_access_token_working(signed_in: Program, pos: SystemState):
    pos.set_scenario("refresh-refused", Setting(on=True))

    assert (signed_in.ask_for_token().status_code, signed_in.get("bills").status_code) == (400, 200)


def test_its_own_scenarios_are_listed_with_their_labels(pos: SystemState):
    labels = {scenario.name: scenario.label for scenario in pos.system.scenarios}

    assert labels == {"access-tokens-expired": "Access tokens expired", "refresh-refused": "Refresh token refused"}


def test_a_common_scenario_is_answered_in_its_error_format(signed_in: Program, pos: SystemState):
    pos.set_scenario("failed-call", Setting(on=True))

    answer = signed_in.get("bills")

    assert (answer.status_code, answer.json()) == (500, {"error": "The system failed to answer the call."})
