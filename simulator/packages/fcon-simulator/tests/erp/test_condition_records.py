"""Tests of ERP 1's condition records, read as SAP's pricing API gives them (issue 124, design decision 3b).

`A_SlsPrcgConditionRecord` is each price's condition record: its rate, currency and creation day,
no change time, and `$expand=to_SlsPrcgCndnRecdValidity` gives its validity. A filter may ask SAP's
day count, `NumberOfDaysSinceLastChange`: -1 for a price never changed since it was made, else the
whole days, in UTC, from its last change to today. Spec: erp-simulator, the prices read by day.
"""

from typing import Any

import pytest
from erp_calls import READ, SERVICES, one, sign_in
from fastapi.testclient import TestClient
from shop_system import Clock

from fcon_simulator.kit import Setting, SystemState

RECORDS = READ + SERVICES + "API_SLSPRICINGCONDITIONRECORD_SRV/A_SlsPrcgConditionRecord"
DAY = 24 * 3600.0
STARTING_PRICES = ["0000001001", "0000001002", "0000001003", "0000001004", "0000001005", "0000001006", "0000001007",
                   "0000001008"]  # fmt: skip


@pytest.fixture
def signed_in(client: TestClient) -> dict[str, str]:
    return sign_in(client)


def records(client: TestClient, signed_in: dict[str, str], where: str) -> list[str]:
    answer = client.get(RECORDS, params={"$filter": where}, headers=signed_in)
    assert answer.status_code == 200, answer.text
    results: list[dict[str, Any]] = answer.json()["d"]["results"]
    return [str(record["ConditionRecord"]) for record in results]


def test_a_condition_record_has_its_rate_quantity_and_creation_day(client: TestClient, signed_in: dict[str, str]):
    answer = client.get(one(RECORDS, "0000001001"), headers=signed_in)

    record = answer.json()["d"]
    del record["__metadata"]
    assert record == {
        "ConditionRecord": "0000001001",
        "ConditionType": "PPR0",
        "ConditionRateValue": "349.00",
        "ConditionCurrency": "INR",
        "ConditionQuantity": "1",
        "ConditionQuantityUnit": "PC",
        "ConditionIsDeleted": False,
        "CreationDate": "/Date(1801353600000)/",  # 2027-01-31, the day the starting set was put in place
    }


def test_a_condition_records_validity_comes_with_it_when_asked(client: TestClient, signed_in: dict[str, str]):
    answer = client.get(one(RECORDS, "0000001001"), params={"$expand": "to_SlsPrcgCndnRecdValidity"}, headers=signed_in)

    [validity] = answer.json()["d"]["to_SlsPrcgCndnRecdValidity"]["results"]
    del validity["__metadata"]
    assert validity == {
        "ConditionRecord": "0000001001",
        "ConditionValidityEndDate": "/Date(1893369600000)/",  # 2029-12-31
        "Material": "FG-1001",
        "SalesOrganization": "1000",
        "DistributionChannel": "10",
        "ConditionType": "PPR0",
        "Customer": "",
        "ConditionValidityStartDate": "/Date(1767225600000)/",  # 2026-01-01
    }


def test_a_price_never_changed_since_it_was_made_counts_minus_one_day(client: TestClient, signed_in: dict[str, str]):
    assert records(client, signed_in, "NumberOfDaysSinceLastChange eq -1") == STARTING_PRICES


def test_a_changed_price_counts_the_whole_days_since_its_change(client: TestClient, state: SystemState, clock: Clock):
    clock.advance(2 * DAY)
    state.change("prices", "0000001001", {"ConditionRateValue": "359.00"})
    clock.advance(DAY)
    signed_in = sign_in(client)  # a sign-in of three days ago has expired

    assert records(client, signed_in, "NumberOfDaysSinceLastChange ge 0 and NumberOfDaysSinceLastChange le 1") == [
        "0000001001"
    ]
    assert records(client, signed_in, "NumberOfDaysSinceLastChange ge 0 and NumberOfDaysSinceLastChange lt 1") == []


def test_a_price_made_later_has_its_own_creation_day(client: TestClient, state: SystemState, clock: Clock):
    clock.advance(3 * DAY)
    state.add("prices", {**state.entry("prices", "0000001001"), "ConditionRecord": "0000001009"})
    signed_in = sign_in(client)

    assert records(client, signed_in, "CreationDate ge datetime'2027-02-03T00:00:00'") == ["0000001009"]
    assert records(client, signed_in, "ConditionRecord eq '0000001009' and NumberOfDaysSinceLastChange eq -1") == [
        "0000001009"
    ]


def test_a_text_field_is_compared_with_le_too(client: TestClient, signed_in: dict[str, str]):
    assert records(client, signed_in, "ConditionRecord le '0000001002'") == ["0000001001", "0000001002"]


def test_a_condition_record_has_no_change_time_to_filter_on(client: TestClient, signed_in: dict[str, str]):
    answer = client.get(RECORDS, params={"$filter": "LastChangeDateTime gt datetimeoffset'2027-01-01T00:00:00Z'"},
                        headers=signed_in)  # fmt: skip

    assert (answer.status_code, answer.json()["error"]["message"]["value"]) == (
        400,
        "Prices have no field 'LastChangeDateTime' to filter on.",
    )


def test_a_customers_price_has_its_customer_on_its_validity(client: TestClient, state: SystemState):
    state.add("prices", {**state.entry("prices", "0000001001"), "ConditionRecord": "0000001009", "Customer": "4711"})
    signed_in = sign_in(client)

    answer = client.get(one(RECORDS, "0000001009"), params={"$expand": "to_SlsPrcgCndnRecdValidity"}, headers=signed_in)

    assert answer.json()["d"]["to_SlsPrcgCndnRecdValidity"]["results"][0]["Customer"] == "4711"


def test_a_validity_lacks_the_field_the_prices_have_lost(
    client: TestClient, state: SystemState, signed_in: dict[str, str]
):
    state.set_scenario("field-removed", Setting(on=True))

    answer = client.get(RECORDS, params={"$expand": "to_SlsPrcgCndnRecdValidity"}, headers=signed_in)

    assert answer.status_code == 200
    assert (
        "ConditionValidityEndDate" not in answer.json()["d"]["results"][0]["to_SlsPrcgCndnRecdValidity"]["results"][0]
    )
