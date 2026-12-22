"""Tests of POS 1's sign-in and the checks on each call (design decisions 1 and 2).

The refresh token traded for access tokens kept in memory, each lasting an hour on the kit's
clock; a call without a current access token refused as not authorized; a call naming another
organization refused; no token in the call log. Spec: pos-simulator, "A program signs in with
its refresh token", "An access token lasts an hour", "Calls name the POS's organization".
"""

import logging
import random
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pos_calls import Clock, Program

from fcon_simulator.kit import SystemState
from fcon_simulator.pos import system
from fcon_simulator.pos.tokens import MAX_TOKENS, AccessTokens
from fcon_simulator.store import Store

NOT_AUTHORIZED = {"code": 57, "message": "You are not authorized to perform this operation."}
NO_SUCH_ORGANIZATION = {"code": 6041, "message": "This organization does not exist."}


def test_the_system_is_pos_1_at_its_own_address():
    pos = system()

    assert (pos.name, pos.title) == ("pos-1", "POS 1")


def test_the_refresh_token_is_traded_for_an_access_token_that_lasts_an_hour(program: Program):
    answer = program.ask_for_token()

    assert answer.status_code == 200
    assert answer.json() == {"access_token": answer.json()["access_token"], "expires_in": 3600, "token_type": "Bearer"}


def test_each_trade_gives_a_new_access_token(program: Program):
    assert program.sign_in() != program.sign_in()


def test_any_client_id_and_secret_are_taken(program: Program):
    assert program.ask_for_token(client_id="another-client", client_secret="another-secret").status_code == 200


def test_another_refresh_token_is_refused_as_the_pos_refuses_it(program: Program):
    answer = program.ask_for_token(refresh_token="1000.another-refresh-token")

    assert (answer.status_code, answer.json()) == (400, {"error": "invalid_code"})


def test_a_grant_other_than_the_refresh_token_is_refused(program: Program):
    answer = program.ask_for_token(grant_type="authorization_code")

    assert (answer.status_code, answer.json()) == (400, {"error": "unsupported_grant_type"})


def test_a_program_with_an_access_token_reads_the_five_invoices_in_pos_format(signed_in: Program):
    answer = signed_in.invoices()

    assert answer.status_code == 200
    assert (answer.json()["code"], answer.json()["message"]) == (0, "success")
    assert [invoice["invoice_number"] for invoice in answer.json()["invoices"]] == [
        "INV-000001",
        "INV-000002",
        "INV-000003",
        "INV-000004",
        "INV-000005",
    ]


def test_an_invoice_is_served_with_its_fields_as_pos_1_serves_them(signed_in: Program, pos: SystemState):
    first = signed_in.invoices().json()["invoices"][0]

    assert first == {
        "invoice_id": "460000000000001",
        "invoice_number": "INV-000001",
        "date": "2027-01-04",
        "customer_name": "Asha Traders",
        "total": 1250.0,
        "currency_code": "INR",
        "status": "paid",
        "last_modified_time": pos.clock().isoformat(),
    }


@pytest.mark.parametrize(
    "authorization",
    [None, "Zoho-oauthtoken 1000.made-up-token", "Bearer {token}", "Zoho-oauthtoken"],
    ids=["none", "unknown", "another-scheme", "no-token"],
)
def test_a_call_without_a_current_access_token_is_not_authorized(signed_in: Program, authorization: str | None):
    headers = {} if authorization is None else {"Authorization": authorization.format(token=signed_in.access_token)}

    answer = signed_in.client.get("/api/v1/invoices", params={"organization_id": "60001"}, headers=headers)

    assert (answer.status_code, answer.json()) == (401, NOT_AUTHORIZED)


def test_an_access_token_works_until_its_hour_is_up(signed_in: Program, clock: Clock):
    clock.advance(3599)

    assert signed_in.invoices().status_code == 200


def test_an_access_token_older_than_an_hour_is_not_authorized(signed_in: Program, clock: Clock):
    clock.advance(3600)

    answer = signed_in.invoices()

    assert (answer.status_code, answer.json()) == (401, NOT_AUTHORIZED)


@pytest.mark.parametrize("organization", ["60002", ""], ids=["another", "empty"])
def test_a_call_naming_another_organization_is_told_it_does_not_exist(signed_in: Program, organization: str):
    answer = signed_in.invoices(organization_id=organization)

    assert (answer.status_code, answer.json()) == (400, NO_SUCH_ORGANIZATION)


def test_a_call_naming_no_organization_is_told_it_does_not_exist(signed_in: Program):
    headers = {"Authorization": f"Zoho-oauthtoken {signed_in.access_token}"}

    answer = signed_in.client.get("/api/v1/invoices", headers=headers)

    assert (answer.status_code, answer.json()) == (400, NO_SUCH_ORGANIZATION)


def test_no_token_shows_in_the_call_log(signed_in: Program, pos: SystemState, caplog: pytest.LogCaptureFixture):
    with caplog.at_level(logging.INFO):
        signed_in.invoices()

    logged = [call.path + call.answer for call in pos.calls()] + [record.getMessage() for record in caplog.records]
    assert [line for line in logged if signed_in.access_token in line or "simulated-refresh-token" in line] == []


def test_the_newest_access_tokens_are_kept_and_the_oldest_forgotten(clock: Clock, pos: SystemState):
    tokens = AccessTokens(pos)
    first = tokens.give(clock())
    newest = [tokens.give(clock()) for _ in range(MAX_TOKENS)]

    assert (tokens.is_current(first, clock()), all(tokens.is_current(one, clock()) for one in newest)) == (False, True)
    assert first not in pos.kept("access-tokens")


def test_access_tokens_are_not_drawn_from_the_seeded_random_numbers(program: Program, pos: SystemState):
    before = pos.rng.getstate()
    program.sign_in()

    assert pos.rng.getstate() == before == random.Random(131).getstate()


def test_an_access_token_given_before_a_reset_and_a_restart_still_works_after_them(clock: Clock, tmp_path: Path):
    store = Store(str(tmp_path / "simulator.sqlite3"))
    before = SystemState(system(), clock=clock, store=store)
    program = Program(TestClient(before.system.app(before)))
    program.sign_in()
    before.reset()

    after = SystemState(system(), clock=clock, store=store)
    program.client = TestClient(after.system.app(after))
    answer = program.invoices()
    store.close()

    assert answer.status_code == 200, answer.text
