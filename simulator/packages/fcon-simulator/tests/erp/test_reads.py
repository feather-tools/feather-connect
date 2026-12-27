"""Tests of the reads through the read iFlow (design decisions 2 and 6, A2 to A4; task 3.6).

OData V2 JSON: a list as `d.results`, one entity as `d` with its version in the `ETag` header,
each with `__metadata`; validity dates as `/Date(ms)/`, change times as `/Date(ms+0000)/`. The
filter a feed needs (changed after a time; test_filters.py has the rest of `$filter` and
`$orderby`), `$top`, `$skip`, `$inlinecount` and `$select`; any other option refused 400. The
system's own answers to the common scenarios.
"""

from datetime import UTC, datetime
from typing import Any

import pytest
from erp_calls import PRICES, PRODUCTS, one, sign_in
from fastapi.testclient import TestClient
from shop_system import START, Clock

from fcon_simulator.kit import Setting, SystemState

START_MS = int(START.timestamp() * 1000)
NO_END_MS = 253402214400000  # 9999-12-31, as the ERP writes "no end"
FROTHING_JUG = {
    "ProductType": "FERT",
    "BaseUnit": "PC",
    "ProductGroup": "COFFEE",
    "GlobalTradeItemNumber": "8900000010066",
    "SalesAreas": "1000/10",
    "TaxClassification": "1",
    "ProductDescription": "Frothing jug",
}


@pytest.fixture
def signed_in(client: TestClient) -> dict[str, str]:
    return sign_in(client)


def results(answer_json: dict[str, Any]) -> list[dict[str, Any]]:
    return answer_json["d"]["results"]


def test_the_products_are_a_list_of_entities(client: TestClient, signed_in: dict[str, str]):
    answer = client.get(PRODUCTS, params={"$format": "json"}, headers=signed_in)

    products = results(answer.json())
    assert (answer.status_code, answer.headers["content-type"]) == (200, "application/json")
    assert [product["Product"] for product in products] == ["FG-1001", "FG-1002", "FG-1003", "FG-1004", "FG-1005"]
    assert products[0] == {
        "__metadata": {
            "uri": f"http://testserver{PRODUCTS}('FG-1001')",
            "type": "API_PRODUCT_SRV.A_ProductType",
            "etag": f'W/"1@{START.isoformat(timespec="microseconds")}"',  # its revision, then its change time
        },
        "Product": "FG-1001",
        "ProductType": "FERT",
        "BaseUnit": "PC",
        "ProductGroup": "COFFEE",
        "ProductDescription": "Espresso machine",
        "LastChangeDateTime": f"/Date({START_MS}+0000)/",
        "CreationDate": "/Date(1801353600000)/",  # 2027-01-31, the day the starting set was put in place
    }


def test_a_price_dates_are_odata_dates(client: TestClient, signed_in: dict[str, str]):
    prices = results(client.get(PRICES, headers=signed_in).json())

    second = next(price for price in prices if price["ConditionRecord"] == "0000001006")
    assert (second["ConditionValidityStartDate"], second["ConditionValidityEndDate"]) == (
        f"/Date({int(datetime(2030, 1, 1, tzinfo=UTC).timestamp() * 1000)})/",
        f"/Date({NO_END_MS})/",
    )
    assert (second["ConditionRateValue"], second["__metadata"]["type"]) == (
        "369.00",
        "API_SLSPRICINGCONDITIONRECORD_SRV.A_SlsPrcgCndnRecdValidityType",
    )


def test_one_product_is_an_entity_with_its_version(client: TestClient, signed_in: dict[str, str]):
    answer = client.get(one(PRODUCTS, "FG-1001"), headers=signed_in)

    entity = answer.json()["d"]
    assert (entity["Product"], "results" in entity) == ("FG-1001", False)
    assert answer.headers["etag"] == entity["__metadata"]["etag"]


def test_one_entity_not_held_is_not_found(client: TestClient, signed_in: dict[str, str]):
    answer = client.get(one(PRICES, "0000009999"), headers=signed_in)

    assert answer.status_code == 404
    assert answer.json()["error"]["message"]["value"] == "Prices hold no '0000009999'."


def test_a_key_that_is_not_a_quoted_text_is_refused(client: TestClient, signed_in: dict[str, str]):
    answer = client.get(PRODUCTS + "(FG-1001)", headers=signed_in)

    assert answer.status_code == 400
    assert answer.json()["error"]["message"]["value"] == "The key must be a quoted text, such as ('FG-1001')."


def test_a_key_with_a_quote_doubled_is_read_as_one_quote(client: TestClient, signed_in: dict[str, str]):
    answer = client.get(one(PRODUCTS, "O''Brien"), headers=signed_in)

    assert answer.json()["error"]["message"]["value"] == 'Products hold no "O\'Brien".'


def product_link(client: TestClient, signed_in: dict[str, str], key: str) -> str:
    """The link a read of the products gives the product `key`."""
    products = results(client.get(PRODUCTS, headers=signed_in).json())
    return next(product["__metadata"]["uri"] for product in products if product["Product"] == key)


@pytest.mark.parametrize("key", ["FG#100", "FG 100", "FG/100", "FG'100"], ids=["hash", "space", "slash", "quote"])
def test_an_entity_link_leads_back_to_it(client: TestClient, signed_in: dict[str, str], state: SystemState, key: str):
    state.add("products", {**FROTHING_JUG, "Product": key})

    followed = client.get(product_link(client, signed_in, key), headers=signed_in)

    assert (followed.status_code, followed.json()["d"]["Product"]) == (200, key)


def test_an_entity_link_encodes_a_percent_sign(client: TestClient, signed_in: dict[str, str], state: SystemState):
    # Checked on the link itself: Starlette's TestClient decodes a path twice, a server once.
    state.add("products", {**FROTHING_JUG, "Product": "FG%100"})

    assert product_link(client, signed_in, "FG%100").endswith("A_Product('FG%25100')")


def test_only_the_prices_changed_after_a_time_are_read(
    client: TestClient, signed_in: dict[str, str], state: SystemState, clock: Clock
):
    clock.advance(60)
    state.change("prices", "0000001001", {"ConditionRateValue": "359.00"})

    answer = client.get(
        PRICES, params={"$filter": "LastChangeDateTime gt datetimeoffset'2027-01-31T08:00:30Z'"}, headers=signed_in
    )

    assert [(price["ConditionRecord"], price["ConditionRateValue"]) for price in results(answer.json())] == [
        ("0000001001", "359.00")
    ]


def test_a_change_read_once_is_not_read_again_at_the_time_shown(
    client: TestClient, signed_in: dict[str, str], state: SystemState, clock: Clock
):
    clock.advance(60.123456)  # a change time finer than the millisecond the ERP shows
    state.change("prices", "0000001001", {"ConditionRateValue": "359.00"})
    shown = client.get(one(PRICES, "0000001001"), headers=signed_in).json()["d"]["LastChangeDateTime"]
    millis = int(shown.removeprefix("/Date(").removesuffix("+0000)/"))
    since = datetime.fromtimestamp(millis / 1000, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")

    answer = client.get(PRICES, params={"$filter": f"LastChangeDateTime gt datetimeoffset'{since}'"}, headers=signed_in)

    assert results(answer.json()) == []


def test_the_prices_come_in_pages_with_their_count(client: TestClient, signed_in: dict[str, str]):
    answer = client.get(PRICES, params={"$top": "2", "$skip": "3", "$inlinecount": "allpages"}, headers=signed_in)

    body = answer.json()["d"]
    assert [price["ConditionRecord"] for price in body["results"]] == ["0000001004", "0000001005"]
    assert body["__count"] == "8"


def test_a_list_holds_every_entity_without_top(client: TestClient, signed_in: dict[str, str], state: SystemState):
    for number in range(2001, 3094):  # 1,093 more, numbered clear of the starting set
        state.add("prices", {**state.entry("prices", "0000001002"), "ConditionRecord": f"{number:010d}"})

    assert len(results(client.get(PRICES, headers=signed_in).json())) == 1101


def test_a_field_kept_for_a_related_record_cannot_be_selected(client: TestClient, signed_in: dict[str, str]):
    answer = client.get(PRODUCTS, params={"$select": "GlobalTradeItemNumber"}, headers=signed_in)

    assert answer.json()["error"]["message"]["value"] == "Products have no field 'GlobalTradeItemNumber' to select."


def test_select_keeps_only_the_fields_named(client: TestClient, signed_in: dict[str, str]):
    answer = client.get(PRODUCTS, params={"$select": "Product,LastChangeDateTime", "$top": "1"}, headers=signed_in)

    product = results(answer.json())[0]
    assert sorted(product) == ["LastChangeDateTime", "Product", "__metadata"]


@pytest.mark.parametrize(
    ("option", "value", "says"),
    [
        ("sap-client", "100", "The query option sap-client is not supported here."),
        ("$filter", "LastChangeDateTime gt datetimeoffset'yesterday'", "'yesterday' is not a time such as 2027-01-31T08:00:00Z."),
        ("$top", "ten", "$top must be a whole number from 0 to 10000, not 'ten'."),
        ("$skip", "10001", "$skip must be a whole number from 0 to 10000, not '10001'."),
        ("$inlinecount", "some", "$inlinecount must be allpages or none, not 'some'."),
        ("$format", "xml", "Only $format=json is answered here."),
        ("$select", "Price", "Products have no field 'Price' to select."),
    ],
    ids=["sap-client", "a-bad-time", "top", "skip", "inlinecount", "format",
         "select"],
)  # fmt: skip
def test_a_query_option_not_supported_is_refused_naming_it(
    client: TestClient, signed_in: dict[str, str], option: str, value: str, says: str
):
    answer = client.get(PRODUCTS, params={option: value}, headers=signed_in)

    assert (answer.status_code, answer.json()["error"]["message"]["value"]) == (400, says)


def test_a_time_with_no_zone_is_read_as_utc(client: TestClient, signed_in: dict[str, str]):
    answer = client.get(
        PRODUCTS, params={"$filter": "LastChangeDateTime gt datetimeoffset'2027-01-31T07:00:00'"}, headers=signed_in
    )

    assert len(results(answer.json())) == 5


def test_the_duplicates_fault_serves_each_entity_twice(
    client: TestClient, signed_in: dict[str, str], state: SystemState
):
    state.set_scenario("duplicates", Setting(on=True))

    assert len(results(client.get(PRODUCTS, headers=signed_in).json())) == 10


@pytest.mark.parametrize(
    ("scenario", "status", "says"),
    [
        ("refused-call", 403, "The call was refused."),
        ("failed-call", 500, "The system failed to answer the call."),
        ("call-limit-reached", 429, "Too many calls: try again in 60 seconds."),
        ("sign-in-expired", 401, "The sign-in has expired."),
        ("sign-in-refused", 401, "The sign-in was refused."),
    ],
)
def test_a_common_scenario_is_answered_as_an_odata_error(
    client: TestClient, signed_in: dict[str, str], state: SystemState, scenario: str, status: int, says: str
):
    state.set_scenario(scenario, Setting(on=True))

    answer = client.get(PRODUCTS, headers=signed_in)

    assert (answer.status_code, answer.json()["error"]["message"]) == (status, {"lang": "en", "value": says})


def test_a_call_limit_says_when_to_try_again(client: TestClient, signed_in: dict[str, str], state: SystemState):
    state.set_scenario("call-limit-reached", Setting(on=True))

    assert client.get(PRODUCTS, headers=signed_in).headers["retry-after"] == "60"


def test_products_are_filtered_by_the_day_they_were_made(client: TestClient, state: SystemState, clock: Clock):
    clock.advance(2 * 24 * 3600.0)
    state.add("products", {**state.entry("products", "FG-1001"), "Product": "FG-2001"})
    state.change("products", "FG-1001", {"ProductDescription": "Espresso machine 2"})
    signed_in = sign_in(client)

    answer = client.get(
        PRODUCTS, params={"$filter": "CreationDate ge datetime'2027-02-01T00:00:00'"}, headers=signed_in
    )

    assert [each["Product"] for each in answer.json()["d"]["results"]] == ["FG-2001"]


# -- one entity and the data faults (design decision 2 of simulator-fixes) -------------------


def test_one_price_changed_moments_ago_is_not_found_while_rows_are_late(
    client: TestClient, signed_in: dict[str, str], state: SystemState, clock: Clock
):
    state.set_scenario("late-rows", Setting(on=True))
    clock.advance(60)
    state.change("prices", "0000001002", {"ConditionRateValue": "135.00"})
    clock.advance(10)

    answer = client.get(one(PRICES, "0000001002"), headers=signed_in)

    assert (answer.status_code, answer.json()["error"]["message"]["value"]) == (404, "Prices hold no '0000001002'.")


def test_one_product_carries_the_added_field(client: TestClient, signed_in: dict[str, str], state: SystemState):
    state.set_scenario("field-added", Setting(on=True))

    assert "added_field" in client.get(one(PRODUCTS, "FG-1001"), headers=signed_in).json()["d"]


def test_one_product_lacks_the_removed_field(client: TestClient, signed_in: dict[str, str], state: SystemState):
    state.set_scenario("field-removed", Setting(on=True))

    assert "ProductDescription" not in client.get(one(PRODUCTS, "FG-1001"), headers=signed_in).json()["d"]
