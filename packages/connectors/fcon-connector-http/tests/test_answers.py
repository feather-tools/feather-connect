"""What an answer of a web API holds: its JSON, a place in it, its records of a key, its own message (issue #210).

Spec: http-connector, "The flow says where the records are", "The API's answer decides between a
refusal and another try"; design.md, Threats (nothing of an answer but the API's own message, cut).
"""

import json
from decimal import Decimal

import pytest

from fcon_connector_http.answers import MISSING, Answer, answer_in, api_message, holding, says_more, value_at
from fcon_sdk.changes import Fail

from .conftest import answer_of


def test_a_number_with_a_point_is_read_as_the_decimal_it_spells():
    assert answer_in(answer_of('{"total": 12.10}'), "/orders").body == {"total": Decimal("12.10")}


@pytest.mark.parametrize("body", ["<html>", "", '{"total": NaN}'], ids=["html", "empty", "not-a-number"])
def test_an_answer_that_is_not_json_fails_naming_its_path(body: str):
    with pytest.raises(Fail, match=r"^the answer of /orders is not JSON$"):
        answer_in(answer_of(body), "/orders")


def test_an_answer_nested_too_deep_fails_naming_its_path(monkeypatch: pytest.MonkeyPatch):
    def too_deep(*_: object, **__: object) -> object:
        """Stands in for the parser: how deep it goes depends on the machine's stack."""
        raise RecursionError

    monkeypatch.setattr(json, "loads", too_deep)
    with pytest.raises(Fail, match=r"^the answer of /orders is not JSON$"):
        answer_in(answer_of("[]"), "/orders")


@pytest.mark.parametrize(
    ("place", "found"),
    [("data.orders", [1]), ("data.missing", MISSING), ("data.orders.first", MISSING), ("a.b", 2)],
    ids=["inside", "missing", "under-a-list", "a-field-with-a-dot"],
)
def test_a_dotted_place_is_followed_field_by_field(place: str, found: object):
    assert value_at({"data": {"orders": [1]}, "a.b": 2}, place) == found


@pytest.mark.parametrize(
    "body",
    [
        {"message": "too low"},
        {"error": "too low"},
        {"error": {"message": "too low"}},
        {"errors": [{"detail": "too low"}]},
        {"errors": ["too low"]},
        {"detail": " too\n low "},
        {"title": "too low"},
    ],
    ids=["message", "error", "error-message", "errors-detail", "errors-text", "spaces", "title"],
)
def test_the_apis_own_message_is_found(body: object):
    assert api_message(answer_of(body, 422)) == "too low"


@pytest.mark.parametrize(
    "body",
    ["<html>", {"price": "secret"}, [1], {"message": 5}, {"message": ""}, {"errors": []}],
    ids=["not-json", "no-message", "a-list", "a-number", "empty", "no-errors"],
)
def test_an_answer_without_a_message_has_none(body: object):
    assert api_message(answer_of(body, 422)) is None


def test_a_long_message_is_cut():
    assert api_message(answer_of({"message": "x" * 5000}, 422)) == "x" * 300 + "..."


@pytest.mark.parametrize(
    ("body", "headers"),
    [
        ([], {"Link": '<https://shop.example.test/api/orders?page=2>; rel="next"'}),
        ({"next_cursor": "c-2"}, {}),
        ({"has_more": True}, {}),
        ({"links": {"next": "/orders?page=2"}}, {}),
        ({"next_cursor": 0}, {}),
        ({"hasMore": 1}, {}),
        ({"next_cursor": 0.0}, {}),
        ({"_links": {"next": {"href": "/orders?page=2"}}}, {}),
    ],
    ids=["link-header", "cursor", "has-more", "links", "a-cursor-of-zero", "has-more-as-1", "a-decimal", "an-object"],
)
def test_an_answer_may_say_itself_that_there_is_more(body: object, headers: dict[str, str]):
    assert says_more(answer_in(answer_of(body, headers=headers), "/orders"))


@pytest.mark.parametrize(
    ("body", "headers"),
    [
        ([], {}),
        ([], {"Link": '<https://shop.example.test/api/orders?page=1>; rel="prev"'}),
        ({"next_cursor": None, "has_more": False, "links": {"next": ""}}, {}),
        ({"orders": [{"next": "x"}]}, {}),
        ({"has_more": 0, "next_cursor": False}, {}),
    ],
    ids=["nothing", "only-prev", "none-left", "a-records-own-field", "no-more-as-0-and-false"],
)
def test_an_answer_that_names_no_next_page_says_no_more(body: object, headers: dict[str, str]):
    assert not says_more(answer_in(answer_of(body, headers=headers), "/orders"))


@pytest.mark.parametrize(
    ("headers", "is_more"),
    [
        ({"Content-Range": "items 0-99/500"}, True),
        ({"Content-Range": "items 0-99/*"}, True),
        ({}, True),
        ({"Content-Range": "items 400-499/500"}, False),
    ],
    ids=["part-of-500", "part-of-unknown", "no-range", "the-last-part"],
)
def test_a_partial_answer_says_there_is_more_unless_its_range_reaches_the_end(headers: dict[str, str], is_more: bool):
    assert says_more(answer_in(answer_of([], 206, headers=headers), "/orders")) is is_more


def test_records_are_found_wherever_the_answer_holds_them():
    body = {"id": "envelope", "data": {"orders": [{"id": 1001, "lines": [{"id": 1001}]}, {"id": 1002}]}}

    found = holding(body, lambda record: record.get("id") == 1001)

    assert found == [{"id": 1001, "lines": [{"id": 1001}]}]


def test_records_nested_too_deep_are_not_looked_for():
    assert holding({"a": {"b": {"c": {"d": {"e": {"id": 1}}}}}}, lambda record: "id" in record) == []


def test_an_answers_print_holds_no_record():
    assert "4711" not in repr(Answer(200, {}, {"id": "4711"}, ({"id": "4711"},)))
