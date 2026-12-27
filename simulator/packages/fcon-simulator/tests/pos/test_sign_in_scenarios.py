"""Tests of POS 1's own sign-in scenarios (design decisions 2 and 3).

`access-tokens-expired` makes every access token given so far expire at the first call after a
test switches it on; `refresh-refused` refuses the refresh token at the token address alone.
Spec: pos-simulator, "A test makes the access tokens expire now", "A refused refresh token gives
no access token", "A refused refresh token leaves the access tokens working".
"""

from pos_calls import Program

from fcon_simulator.control import Control
from fcon_simulator.kit import Setting, SystemState

NOT_AUTHORIZED = {"code": 57, "message": "You are not authorized to perform this operation."}


def expire_now(pos: SystemState, share: int = 100) -> None:
    pos.set_scenario("access-tokens-expired", Setting(on=True, share=share))


def test_pos_own_sign_in_scenarios_are_listed_with_their_labels(pos: SystemState):
    labels = {scenario.name: scenario.label for scenario in pos.scenarios}

    assert (labels["access-tokens-expired"], labels["refresh-refused"]) == (
        "Access tokens expired",
        "Refresh token refused",
    )


def test_an_access_token_given_before_the_switch_is_not_authorized(signed_in: Program, pos: SystemState):
    expire_now(pos)

    answer = signed_in.invoices()

    assert (answer.status_code, answer.json()) == (401, NOT_AUTHORIZED)


def test_an_access_token_given_after_the_switch_reads_the_invoices(signed_in: Program, pos: SystemState):
    expire_now(pos)
    signed_in.sign_in()

    assert signed_in.invoices().status_code == 200


def test_the_old_access_token_stays_expired_after_a_new_one_is_given(signed_in: Program, pos: SystemState):
    old = signed_in.access_token
    expire_now(pos)
    signed_in.sign_in()
    signed_in.access_token = old

    assert signed_in.invoices().status_code == 401


def test_a_new_access_token_keeps_working_while_the_switch_stays_on(signed_in: Program, pos: SystemState):
    expire_now(pos)
    signed_in.invoices()
    signed_in.sign_in()
    signed_in.invoices()

    assert signed_in.invoices().status_code == 200


def test_switching_it_on_again_expires_the_access_tokens_given_since(signed_in: Program, pos: SystemState):
    expire_now(pos)
    signed_in.sign_in()
    pos.set_scenario("access-tokens-expired", Setting(on=False))
    expire_now(pos)

    assert signed_in.invoices().status_code == 401


def test_switching_it_on_once_more_expires_the_access_tokens_given_since(signed_in: Program, pos: SystemState):
    expire_now(pos)
    signed_in.sign_in()
    expire_now(pos)

    assert signed_in.invoices().status_code == 401


def test_giving_every_scenario_one_share_leaves_a_new_access_token_working(signed_in: Program, pos: SystemState):
    expire_now(pos)
    signed_in.sign_in()

    Control({"pos-1": pos}).set_every_scenario("pos-1", {"share": 25})

    assert signed_in.invoices().status_code == 200


def test_saving_the_scenarios_again_leaves_a_new_access_token_working(signed_in: Program, pos: SystemState):
    expire_now(pos)
    signed_in.sign_in()

    Control({"pos-1": pos}).set_scenarios(
        "pos-1", {"access-tokens-expired": {"on": True}, "failed-call": {"on": False}}
    )

    assert signed_in.invoices().status_code == 200


def test_switching_it_on_from_off_among_the_scenarios_saved_expires_the_access_tokens(
    signed_in: Program, pos: SystemState
):
    Control({"pos-1": pos}).set_scenarios("pos-1", {"access-tokens-expired": {"on": True}})

    assert signed_in.invoices().status_code == 401


def test_switching_it_on_alone_through_the_control_once_more_expires_the_access_tokens_given_since(
    signed_in: Program, pos: SystemState
):
    control = Control({"pos-1": pos})
    control.set_scenario("pos-1", "access-tokens-expired", {"on": True})
    signed_in.sign_in()

    control.set_scenario("pos-1", "access-tokens-expired", {"on": True})

    assert signed_in.invoices().status_code == 401


def test_switching_the_flaky_calls_back_on_with_it_set_expires_the_access_tokens(signed_in: Program, pos: SystemState):
    pos.set_flaky(False)
    expire_now(pos)
    signed_in.sign_in()
    signed_in.invoices()

    pos.set_flaky(True)

    assert signed_in.invoices().status_code == 401


def test_its_share_of_calls_does_not_apply(signed_in: Program, pos: SystemState):
    expire_now(pos, share=1)

    assert signed_in.invoices().status_code == 401


def test_the_refresh_token_is_refused_while_a_test_has_it_refused(program: Program, pos: SystemState):
    pos.set_scenario("refresh-refused", Setting(on=True))

    answer = program.ask_for_token()

    assert (answer.status_code, answer.json()) == (400, {"error": "invalid_code"})


def test_a_current_access_token_still_reads_the_invoices_while_the_refresh_token_is_refused(
    signed_in: Program, pos: SystemState
):
    pos.set_scenario("refresh-refused", Setting(on=True))

    assert len(signed_in.invoices().json()["invoices"]) == 5


def test_a_reset_leaves_the_access_tokens_working(signed_in: Program, pos: SystemState):
    pos.reset()

    assert signed_in.invoices().status_code == 200
