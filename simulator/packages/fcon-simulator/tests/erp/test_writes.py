"""Tests of the writes through the write iFlow (design decisions 4 and 5, A5; task 3.7).

A GET through either iFlow with `X-CSRF-Token: Fetch` answers the sign-in's security token; a
PATCH of one entity sends it and the version read (`If-Match`): 204 with the new version; 403
without the token or with another; 428 without a version; 412 with a stale one; 400 for a body
it cannot take. The scenarios csrf-fetch-failed, csrf-token-expired and stale-etag.
"""

import pytest
from erp_calls import PRICES_PATH, PRODUCTS_PATH, READ, WRITE, one, sign_in
from fastapi.testclient import TestClient
from shop_system import Clock

from fcon_simulator.kit import Setting, SystemState

PRICE = "0000001001"
WRITE_PRICE = one(WRITE + PRICES_PATH, PRICE)
WRITE_PRODUCT = one(WRITE + PRODUCTS_PATH, "FG-1001")


class Program:
    """A program signed in to ERP 1, as a connector writes through it."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.signed_in = sign_in(client)

    def fetch(self, path: str = WRITE_PRICE) -> str | None:
        answer = self.client.get(path, headers={**self.signed_in, "X-CSRF-Token": "Fetch"})
        return answer.headers.get("x-csrf-token")

    def version(self, path: str = WRITE_PRICE) -> str:
        return self.client.get(path, headers=self.signed_in).headers["etag"]

    def patch(self, body: object, token: str | None, version: str | None, path: str = WRITE_PRICE):
        headers = dict(self.signed_in)
        if token is not None:
            headers["X-CSRF-Token"] = token
        if version is not None:
            headers["If-Match"] = version
        return self.client.patch(path, json=body, headers=headers)


@pytest.fixture
def program(client: TestClient) -> Program:
    return Program(client)


def amount(state: SystemState) -> str:
    return str(state.entry("prices", PRICE)["ConditionRateValue"])


def assert_csrf_refused(answer_status: int, required: str | None, message: str) -> None:
    assert (answer_status, required, message) == (403, "Required", "CSRF token validation failed")


# -- the security token --------------------------------------------------------------


def test_a_fetch_answers_the_security_token(program: Program):
    token = program.fetch()

    assert token and token != "Required"


def test_a_sign_in_fetches_the_same_token_each_time_through_either_iflow(program: Program):
    assert program.fetch() == program.fetch(one(READ + PRICES_PATH, PRICE))


def test_each_sign_in_has_a_token_of_its_own(client: TestClient, program: Program):
    assert program.fetch() != Program(client).fetch()


def test_a_read_without_fetch_answers_no_token(client: TestClient, program: Program):
    assert "x-csrf-token" not in client.get(WRITE_PRICE, headers=program.signed_in).headers


def test_a_fetch_that_fails_answers_500_with_no_token(client: TestClient, program: Program, state: SystemState):
    state.set_scenario("csrf-fetch-failed", Setting(on=True))

    answer = client.get(WRITE_PRICE, headers={**program.signed_in, "X-CSRF-Token": "Fetch"})

    assert (answer.status_code, "x-csrf-token" in answer.headers) == (500, False)
    assert answer.json()["error"]["message"]["value"] == "The security token could not be fetched."


# -- a change -------------------------------------------------------------------------


def test_a_change_with_the_token_and_the_version_is_made(program: Program, state: SystemState, clock: Clock):
    token, version = program.fetch(), program.version()
    clock.advance(1)

    answer = program.patch({"ConditionRateValue": "359.00"}, token, version)

    assert (answer.status_code, amount(state)) == (204, "359.00")
    assert answer.headers["etag"] == program.version() != version


def test_a_change_of_a_product_is_made(program: Program, state: SystemState):
    answer = program.patch(
        {"ProductDescription": "Espresso machine, dual boiler"}, program.fetch(), program.version(WRITE_PRODUCT),
        WRITE_PRODUCT,
    )  # fmt: skip

    assert answer.status_code == 204
    assert state.entry("products", "FG-1001")["ProductDescription"] == "Espresso machine, dual boiler"


def test_a_validity_date_is_taken_as_an_odata_date(program: Program, state: SystemState):
    answer = program.patch({"ConditionValidityEndDate": "/Date(1924905600000)/"}, program.fetch(), program.version())

    assert answer.status_code == 204
    assert state.entry("prices", PRICE)["ConditionValidityEndDate"] == "2030-12-31"


def test_a_change_without_the_token_is_refused(program: Program, state: SystemState):
    answer = program.patch({"ConditionRateValue": "359.00"}, None, program.version())

    assert_csrf_refused(
        answer.status_code, answer.headers.get("x-csrf-token"), answer.json()["error"]["message"]["value"]
    )
    assert amount(state) == "349.00"


def test_a_change_with_another_sign_in_token_is_refused(client: TestClient, program: Program):
    answer = program.patch({"ConditionRateValue": "359.00"}, Program(client).fetch(), program.version())

    assert answer.status_code == 403


def test_a_change_while_the_token_has_expired_is_refused(program: Program, state: SystemState):
    token = program.fetch()
    state.set_scenario("csrf-token-expired", Setting(on=True))

    answer = program.patch({"ConditionRateValue": "359.00"}, token, program.version())

    assert_csrf_refused(
        answer.status_code, answer.headers.get("x-csrf-token"), answer.json()["error"]["message"]["value"]
    )
    assert amount(state) == "349.00"


def test_after_the_token_expired_the_next_fetch_answers_a_new_one(program: Program, state: SystemState):
    token = program.fetch()
    state.set_scenario("csrf-token-expired", Setting(on=True))
    program.patch({"ConditionRateValue": "359.00"}, token, program.version())
    state.set_scenario("csrf-token-expired", Setting(on=False))

    renewed = program.fetch()

    assert renewed != token
    assert program.patch({"ConditionRateValue": "359.00"}, renewed, program.version()).status_code == 204


def test_a_change_without_a_version_is_refused(program: Program):
    answer = program.patch({"ConditionRateValue": "359.00"}, program.fetch(), None)

    assert answer.status_code == 428
    assert answer.json()["error"]["message"]["value"] == "Send the version read, in If-Match."


def test_a_change_with_a_version_changed_meanwhile_is_refused(program: Program, state: SystemState, clock: Clock):
    token, version = program.fetch(), program.version()
    clock.advance(1)
    state.change("prices", PRICE, {"ConditionRateValue": "355.00"})

    answer = program.patch({"ConditionRateValue": "359.00"}, token, version)

    assert (answer.status_code, amount(state)) == (412, "355.00")
    assert answer.json()["error"]["message"]["value"] == "The entity was changed by someone else since it was read."


def test_a_version_read_before_a_change_at_the_same_time_is_stale(program: Program, state: SystemState):
    token, version = program.fetch(), program.version()
    state.change("prices", PRICE, {"ConditionRateValue": "355.00"})  # the clock stands still

    answer = program.patch({"ConditionRateValue": "359.00"}, token, version)

    assert program.version() != version
    assert (answer.status_code, amount(state)) == (412, "355.00")


def test_two_changes_at_the_same_time_answer_two_versions(program: Program):
    token = program.fetch()

    first = program.patch({"ConditionRateValue": "355.00"}, token, program.version()).headers["etag"]
    second = program.patch({"ConditionRateValue": "359.00"}, token, first).headers["etag"]

    assert first != second == program.version()


def test_a_stale_etag_refuses_every_change(program: Program, state: SystemState):
    token, version = program.fetch(), program.version()
    state.set_scenario("stale-etag", Setting(on=True))

    assert program.patch({"ConditionRateValue": "359.00"}, token, version).status_code == 412


def test_a_change_of_an_entity_not_held_is_not_found(program: Program):
    answer = program.patch({"ConditionRateValue": "1.00"}, program.fetch(), 'W/"x"', one(WRITE + PRICES_PATH, "9"))

    assert answer.status_code == 404


def test_a_change_without_a_sign_in_is_refused_before_the_token(client: TestClient):
    assert client.patch(WRITE_PRICE, json={"ConditionRateValue": "1.00"}).status_code == 401


@pytest.mark.parametrize(
    ("body", "says"),
    [
        ({"Price": "1.00"}, "Prices have no field 'Price' to change."),
        ({"ConditionRecord": "0000002000"}, "The Condition record of an entity cannot change."),
        ({"ConditionRateValue": "cheap"}, "Amount must be a number, not 'cheap'."),
        ({"ConditionCurrency": "rupee"}, "ConditionCurrency must be a currency code of three capital letters, such as INR."),
        ({"ConditionValidityStartDate": "tomorrow"}, "Valid from must be a date such as 2027-01-31, not 'tomorrow'."),
        ([1], "The body must be a JSON object."),
    ],
    ids=["unknown-field", "the-key", "amount", "currency", "date", "not-an-object"],
)  # fmt: skip
def test_a_body_it_cannot_take_is_refused_saying_what_is_wrong(program: Program, body: object, says: str):
    answer = program.patch(body, program.fetch(), program.version())

    assert (answer.status_code, answer.json()["error"]["message"]["value"]) == (400, says)


@pytest.mark.parametrize(
    "sent", ["/Date(999999999999999)/", "/Date(-999999999999999)/"], ids=["after-9999", "before-1"]
)
def test_a_date_out_of_the_calendar_is_refused(program: Program, state: SystemState, sent: str):
    answer = program.patch({"ConditionValidityEndDate": sent}, program.fetch(), program.version())

    assert (answer.status_code, answer.json()["error"]["message"]["value"]) == (
        400,
        f"ConditionValidityEndDate must be a date from the year 1 to 9999, not {sent!r}.",
    )
    assert state.entry("prices", PRICE)["ConditionValidityEndDate"] == "2029-12-31"


@pytest.mark.parametrize(
    "body",
    [{"ConditionValidityEndDate": "2025-12-31"}, {"ConditionValidityStartDate": "2030-01-01"}],
    ids=["ends-before-the-start-held", "starts-after-the-end-held"],
)
def test_a_price_that_would_end_before_it_starts_is_refused(program: Program, state: SystemState, body: object):
    answer = program.patch(body, program.fetch(), program.version())

    assert (answer.status_code, answer.json()["error"]["message"]["value"]) == (
        400,
        "A price cannot end (Valid to) before it starts (Valid from).",
    )
    assert state.entry("prices", PRICE)["ConditionValidityStartDate"] == "2026-01-01"
    assert state.entry("prices", PRICE)["ConditionValidityEndDate"] == "2029-12-31"


def test_a_price_may_end_the_day_it_starts(program: Program, state: SystemState):
    body = {"ConditionValidityStartDate": "2027-03-01", "ConditionValidityEndDate": "/Date(1803859200000)/"}

    assert program.patch(body, program.fetch(), program.version()).status_code == 204
    assert state.entry("prices", PRICE)["ConditionValidityEndDate"] == "2027-03-01"


def test_a_body_that_is_not_json_is_refused(client: TestClient, program: Program):
    headers = {**program.signed_in, "X-CSRF-Token": program.fetch() or "", "If-Match": program.version()}

    answer = client.patch(WRITE_PRICE, content=b"{not json", headers=headers)

    assert (answer.status_code, answer.json()["error"]["message"]["value"]) == (400, "The body is not JSON.")
