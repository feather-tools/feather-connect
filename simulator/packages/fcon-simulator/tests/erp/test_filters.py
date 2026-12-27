"""Tests of the reads' `$filter` and `$orderby` (issue 124, design decision 10; task 3.2).

`$filter` is comparisons (`eq`, `gt`, `ge`) joined by `and`, on a kind's served fields and the
change time; `'text'` with its quotes doubled, `datetimeoffset'...'` and `datetime'...'` (a date
field compared by its day, the change time to the millisecond). `$orderby` is a comma list of
those fields, each optionally `asc`. Anything else is refused 400, naming what is wrong. Spec:
erp-simulator, "A read can start after a key".
"""

from typing import Any

import pytest
from erp_calls import PRICES, PRODUCTS, sign_in
from fastapi.testclient import TestClient
from shop_system import Clock

from fcon_simulator.kit import Setting, SystemState


@pytest.fixture
def signed_in(client: TestClient) -> dict[str, str]:
    return sign_in(client)


def keys(client: TestClient, signed_in: dict[str, str], path: str, **options: str) -> list[str]:
    answer = client.get(path, params={f"${name}": value for name, value in options.items()}, headers=signed_in)
    assert answer.status_code == 200, answer.text
    results: list[dict[str, Any]] = answer.json()["d"]["results"]
    return [str(entity.get("Product", entity.get("ConditionRecord"))) for entity in results]


def refusal(client: TestClient, signed_in: dict[str, str], path: str, **options: str) -> tuple[int, str]:
    answer = client.get(path, params={f"${name}": value for name, value in options.items()}, headers=signed_in)
    return answer.status_code, answer.json()["error"]["message"]["value"]


def test_the_products_after_a_key_come_in_the_order_of_their_numbers(client: TestClient, signed_in: dict[str, str]):
    assert keys(client, signed_in, PRODUCTS, filter="Product gt 'FG-1003'", orderby="Product") == ["FG-1004", "FG-1005"]


def test_comparisons_joined_by_and_must_all_hold(client: TestClient, signed_in: dict[str, str]):
    where = "ConditionType eq 'PPR0' and SalesOrganization eq '2000' and DistributionChannel eq '10'"

    assert keys(client, signed_in, PRICES, filter=where) == ["0000001007"]


def test_a_price_is_found_by_its_customer(client: TestClient, signed_in: dict[str, str], state: SystemState):
    state.add("prices", {**state.entry("prices", "0000001001"), "ConditionRecord": "0000001009", "Customer": "4711"})

    assert keys(client, signed_in, PRICES, filter="Customer eq '4711'") == ["0000001009"]


def test_a_price_added_without_a_customer_is_for_none(state: SystemState):
    price = {name: value for name, value in state.entry("prices", "0000001001").items() if name != "Customer"}

    assert state.add("prices", {**price, "ConditionRecord": "0000001009"})["Customer"] == ""


def test_ge_takes_the_key_given_too(client: TestClient, signed_in: dict[str, str]):
    assert keys(client, signed_in, PRODUCTS, filter="Product ge 'FG-1004'") == ["FG-1004", "FG-1005"]


def test_a_date_field_is_compared_by_its_day(client: TestClient, signed_in: dict[str, str]):
    where = "ConditionValidityStartDate eq datetime'2030-01-01T00:00:00'"

    assert keys(client, signed_in, PRICES, filter=where) == ["0000001006"]


def test_a_quote_doubled_in_a_text_is_one_quote(client: TestClient, signed_in: dict[str, str], state: SystemState):
    state.add("products", {**state.entry("products", "FG-1002"), "Product": "O'Brien"})

    assert keys(client, signed_in, PRODUCTS, filter="Product eq 'O''Brien'") == ["O'Brien"]


def test_and_inside_a_quoted_text_joins_nothing(client: TestClient, signed_in: dict[str, str], state: SystemState):
    state.change("products", "FG-1003", {"ProductDescription": "Salt and pepper"})

    assert keys(client, signed_in, PRODUCTS, filter="ProductDescription eq 'Salt and pepper'") == ["FG-1003"]


def test_a_number_field_is_compared_as_a_number(client: TestClient, signed_in: dict[str, str]):
    assert keys(client, signed_in, PRICES, filter="ConditionRateValue gt '300'") == [
        "0000001001",
        "0000001006",
        "0000001007",
        "0000001008",
    ]


def test_the_change_time_is_compared_to_the_millisecond(
    client: TestClient, signed_in: dict[str, str], state: SystemState, clock: Clock
):
    clock.advance(60.123456)
    state.change("prices", "0000001002", {"ConditionRateValue": "130.00"})

    shown = "LastChangeDateTime eq datetimeoffset'2027-01-31T08:01:00.123Z'"
    assert keys(client, signed_in, PRICES, filter=shown) == ["0000001002"]
    assert keys(client, signed_in, PRICES, filter=shown.replace(" eq ", " gt ")) == []


def test_the_change_time_from_a_time_takes_that_time_too(client: TestClient, signed_in: dict[str, str]):
    where = "LastChangeDateTime ge datetimeoffset'2027-01-31T08:00:00Z'"

    assert len(keys(client, signed_in, PRODUCTS, filter=where)) == 5


def test_the_order_asked_for_is_by_change_time_then_key(
    client: TestClient, signed_in: dict[str, str], state: SystemState, clock: Clock
):
    clock.advance(1)
    state.change("products", "FG-1004", {"ProductDescription": "Water filter, large"})
    clock.advance(1)
    state.change("products", "FG-1002", {"ProductDescription": "Coffee grinder, burr"})

    order = keys(client, signed_in, PRODUCTS, orderby="LastChangeDateTime,Product asc")
    assert order == ["FG-1001", "FG-1003", "FG-1005", "FG-1004", "FG-1002"]


def test_changes_within_one_millisecond_are_ordered_by_key(
    client: TestClient, signed_in: dict[str, str], state: SystemState, clock: Clock
):
    clock.advance(1.0001)
    state.change("products", "FG-1005", {"ProductDescription": "Descaling kit, large"})
    clock.advance(0.0001)  # the same millisecond as the ERP shows it
    state.change("products", "FG-1002", {"ProductDescription": "Coffee grinder, burr"})

    where = "LastChangeDateTime gt datetimeoffset'2027-01-31T08:00:00Z'"
    assert keys(client, signed_in, PRODUCTS, filter=where, orderby="LastChangeDateTime,Product") == [
        "FG-1002",
        "FG-1005",
    ]


def test_a_number_field_is_ordered_as_numbers(client: TestClient, signed_in: dict[str, str]):
    order = keys(client, signed_in, PRICES, orderby="ConditionRateValue", filter="SalesOrganization eq '1000'")

    assert order[:3] == ["0000001005", "0000001004", "0000001003"]  # 12.50, 19.90, 59.00 before 129.00


def test_a_filter_on_a_field_a_served_entry_lacks_matches_nothing(
    client: TestClient, signed_in: dict[str, str], state: SystemState
):
    state.set_scenario("field-removed", Setting(on=True))

    assert keys(client, signed_in, PRODUCTS, filter="ProductDescription eq 'Espresso machine'") == []


@pytest.mark.parametrize(
    ("option", "value", "says"),
    [
        ("filter", "Product ne 'FG-1003'", "The filter's comparisons are eq, gt, ge, lt and le, not 'ne'."),
        ("filter", "Product eq 'FG-1001' or Product eq 'FG-1002'",
         "The filter must be comparisons joined by and, such as Product gt 'FG-1001', not \"or Product eq 'FG-1002'\"."),
        ("filter", "Product eq", "The filter must be comparisons joined by and, such as Product gt 'FG-1001', not 'Product eq'."),
        ("filter", "Price eq '1'", "Products have no field 'Price' to filter on."),
        ("filter", "GlobalTradeItemNumber eq '8900000010011'", "Products have no field 'GlobalTradeItemNumber' to filter on."),
        ("filter", "Product eq FG-1001", "Product is compared with a quoted text, such as 'FG-1001', not 'FG-1001'."),
        ("filter", "Product eq datetime'2027-01-31T00:00:00'",
         "Product is compared with a quoted text, such as 'FG-1001', not \"datetime'2027-01-31T00:00:00'\"."),
        ("filter", "LastChangeDateTime gt '2027-01-31'",
         "LastChangeDateTime is compared with a time, such as datetimeoffset'2027-01-31T08:00:00Z', not \"'2027-01-31'\"."),
        ("filter", "LastChangeDateTime gt datetimeoffset'yesterday'", "'yesterday' is not a time such as 2027-01-31T08:00:00Z."),
        ("orderby", "Product desc", "$orderby takes fields in ascending order, such as LastChangeDateTime,Product, not 'Product desc'."),
        ("orderby", "Price", "Products have no field 'Price' to order by."),
    ],
    ids=["operator", "or", "no-literal", "unknown-field", "hidden-field", "unquoted", "a-time-for-a-text",
         "a-text-for-a-time", "a-bad-time", "descending", "order-by-unknown-field"],
)  # fmt: skip
def test_a_filter_or_order_not_taken_is_refused_naming_what_is_wrong(
    client: TestClient, signed_in: dict[str, str], option: str, value: str, says: str
):
    assert refusal(client, signed_in, PRODUCTS, **{option: value}) == (400, says)


def test_a_number_field_compared_with_a_text_not_a_number_is_refused(client: TestClient, signed_in: dict[str, str]):
    assert refusal(client, signed_in, PRICES, filter="ConditionRateValue gt 'cheap'") == (
        400,
        "ConditionRateValue is compared with a number in quotes, such as '349.00', not \"'cheap'\".",
    )
