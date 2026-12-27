"""Tests of the security token's session and of the failure scenarios that act once on a posting (sap-s4-cpi-writes, design 9).

A token fetch sets a session cookie, which ERP 1 does not check. `answer-lost` makes the next
document posted and answers 504 as the integration layer does on a timeout; `csrf-token-expired-once`
refuses the next posting's token; each then switches itself off. Spec: erp-simulator, "The security
token comes with a session", "A posting's answer can be lost", "A security token can expire once".
"""

import pytest
from fastapi.testclient import TestClient
from test_postings import DOCUMENTS, ORDERS, Program, goods_issue, order

from fcon_simulator.kit import Setting, SystemState

SOURCE = "x-fcon-source"


@pytest.fixture
def program(client: TestClient) -> Program:
    return Program(client)


def fetch(program: Program) -> tuple[str, str]:
    """A new security token's fetch: the token and the cookie set with it."""
    fetched = program.client.get(ORDERS, params={"$top": "0"}, headers={**program.signed_in, "X-CSRF-Token": "Fetch"})
    return fetched.headers["x-csrf-token"], fetched.headers["set-cookie"]


# -- the token's session ---------------------------------------------------------------


def test_a_security_token_comes_with_a_session_cookie(program: Program):
    _token, cookie = fetch(program)

    assert cookie.startswith("SAP_SESSIONID_ERP1_100=")


def test_a_read_without_fetch_sets_no_session(program: Program):
    answer = program.client.get(ORDERS, params={"$top": "0"}, headers=program.signed_in)

    assert "set-cookie" not in answer.headers


# -- the answer lost after posting -----------------------------------------------------


def test_with_the_answer_lost_the_document_is_made(program: Program, state: SystemState):
    state.set_scenario("answer-lost", Setting(on=True))

    program.post(ORDERS, order())

    assert [made["PurchaseOrderByCustomer"] for made in state.entries("sales-orders")] == ["INV-000001"]


def test_with_the_answer_lost_the_integration_layer_answers_504(program: Program, state: SystemState):
    state.set_scenario("answer-lost", Setting(on=True))

    answer = program.post(DOCUMENTS, goods_issue())

    assert (answer.status_code, answer.headers[SOURCE]) == (504, "cpi")


def test_the_answer_lost_switches_itself_off(program: Program, state: SystemState):
    state.set_scenario("answer-lost", Setting(on=True))
    program.post(ORDERS, order())

    assert program.post(ORDERS, order()).status_code == 201
    assert not state.setting("answer-lost").on


def test_the_answer_lost_waits_for_a_document_made(program: Program, state: SystemState):
    state.set_scenario("answer-lost", Setting(on=True))
    program.post(ORDERS, order(SoldToParty=None))

    assert state.setting("answer-lost").on


# -- the security token expiring once --------------------------------------------------


def test_with_the_token_expiring_once_the_next_posting_is_refused(program: Program, state: SystemState):
    state.set_scenario("csrf-token-expired-once", Setting(on=True))

    answer = program.post(ORDERS, order())

    assert (answer.status_code, answer.headers["x-csrf-token"]) == (403, "Required")
    assert state.entries("sales-orders") == []


def test_after_the_token_expired_once_a_new_token_posts(program: Program, state: SystemState):
    state.set_scenario("csrf-token-expired-once", Setting(on=True))
    program.post(ORDERS, order())
    program.token, _cookie = fetch(program)

    answer = program.post(ORDERS, order())

    assert (answer.status_code, answer.json()["d"]["SalesOrder"]) == (201, "1000000001")
    assert not state.setting("csrf-token-expired-once").on
