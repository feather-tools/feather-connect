"""Tests of ERP 1's sign-in (design decision 5, A6; task 3.4).

OAuth 2.0 client credentials at /oauth/token, with any client id and secret; a bearer token valid
an hour on the simulator's clock; an iFlow call without one, or with an unknown or expired one,
refused 401; at most MAX_SIGN_INS kept, the oldest dropped; all forgotten at reset.
"""

from pathlib import Path

import pytest
from erp_calls import CLIENT, PRICES_PATH, PRODUCTS, TOKEN, WRITE, one, sign_in
from fastapi.testclient import TestClient
from shop_system import Clock

from fcon_simulator.erp import sign_in as sign_in_module
from fcon_simulator.kit import SimulatedSystem, SystemState
from fcon_simulator.store import Store


def test_any_client_id_and_secret_sign_in(client: TestClient):
    answer = client.post(TOKEN, data={"grant_type": "client_credentials"}, auth=("someone", "anything"))

    body = answer.json()
    assert answer.status_code == 200 and body["access_token"]
    assert (body["token_type"], body["expires_in"]) == ("bearer", 3600)


def test_each_sign_in_gets_a_token_of_its_own(client: TestClient):
    assert sign_in(client) != sign_in(client)


def test_a_sign_in_without_client_credentials_is_refused(client: TestClient):
    answer = client.post(TOKEN, data={"grant_type": "client_credentials"})

    assert (answer.status_code, answer.json()) == (401, {"error": "invalid_client"})


@pytest.mark.parametrize("authorization", ["Basic not-base64!", "Basic " + "OnNlY3JldA==", "Bearer x"],
                         ids=["not-base64", "no-client-id", "not-basic"])  # fmt: skip
def test_a_sign_in_without_a_client_id_in_basic_auth_is_refused(client: TestClient, authorization: str):
    answer = client.post(TOKEN, data={"grant_type": "client_credentials"}, headers={"Authorization": authorization})

    assert answer.status_code == 401


def test_a_sign_in_of_another_grant_type_is_refused(client: TestClient):
    answer = client.post(TOKEN, data={"grant_type": "password"}, auth=CLIENT)

    assert (answer.status_code, answer.json()) == (400, {"error": "unsupported_grant_type"})


def test_a_read_without_a_sign_in_is_refused(client: TestClient):
    answer = client.get(PRODUCTS)

    assert (answer.status_code, answer.headers["www-authenticate"]) == (401, "Bearer")
    assert answer.json()["error"]["message"]["value"] == "Sign in first: send a bearer token from /oauth/token."
    assert "FG-1001" not in answer.text


def test_a_read_with_a_signed_in_token_is_answered(client: TestClient):
    assert client.get(PRODUCTS, headers=sign_in(client)).status_code == 200


def test_a_read_with_an_unknown_token_is_refused(client: TestClient):
    assert client.get(PRODUCTS, headers={"Authorization": "Bearer made-up"}).status_code == 401


def test_a_read_with_basic_auth_is_refused(client: TestClient):
    assert client.get(PRODUCTS, auth=CLIENT).status_code == 401


def test_a_token_expires_after_an_hour(client: TestClient, clock: Clock):
    signed_in = sign_in(client)
    clock.advance(3600)

    assert client.get(PRODUCTS, headers=signed_in).status_code == 401


def test_only_the_last_sign_ins_are_kept(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sign_in_module, "MAX_SIGN_INS", 2)
    first, second, third = sign_in(client), sign_in(client), sign_in(client)

    statuses = [client.get(PRODUCTS, headers=one).status_code for one in (first, second, third)]

    assert statuses == [401, 200, 200]


def test_a_reset_forgets_the_sign_ins(client: TestClient, state: SystemState):
    signed_in = sign_in(client)

    state.reset()

    assert client.get(PRODUCTS, headers=signed_in).status_code == 401


def test_apps_built_again_on_one_state_share_its_sign_ins(client: TestClient, state: SystemState):
    signed_in = sign_in(client)
    listeners = len(state.reset_listeners)

    with TestClient(state.system.app(state)) as built_again:
        assert built_again.get(PRODUCTS, headers=signed_in).status_code == 200
    assert len(state.reset_listeners) == listeners  # nothing listens twice


def test_a_program_signed_in_before_a_restart_is_still_signed_in_after_it(
    erp: SimulatedSystem, clock: Clock, tmp_path: Path
):
    store = Store(str(tmp_path / "simulator.sqlite3"))
    with TestClient(erp.app(SystemState(erp, clock=clock, store=store))) as before:
        headers = sign_in(before)
        price = WRITE + one(PRICES_PATH, "0000001001")
        token = before.get(price, headers={**headers, "X-CSRF-Token": "Fetch"}).headers["x-csrf-token"]
        version = before.get(price, headers=headers).headers["etag"]

    with TestClient(erp.app(SystemState(erp, clock=clock, store=store))) as after:
        read = after.get(PRODUCTS, headers=headers)
        written = after.patch(
            price,
            json={"ConditionRateValue": "359.00"},
            headers={**headers, "X-CSRF-Token": token, "If-Match": version},
        )
    store.close()

    assert read.status_code == 200
    assert written.status_code == 204, written.text
