"""How pages follow: a page number, an offset, a cursor, a link, or the flow's own function (design decision 5).

Spec: http-connector, "Pages follow in the way the flow names", "More pages than the flow knows of
are never taken for the end", "A page seen before stops the read".
"""

from collections.abc import Mapping
from dataclasses import replace

import pytest

from fcon_connector_http.answers import Answer
from fcon_connector_http.calls import Request
from fcon_connector_http.pages import CursorIn, NextLink, Offset, PageNumber, checked_pages
from fcon_sdk.changes import Fail

from .conftest import refused_as

ORDERS = Request("https://shop.example.test/orders", {"status": "paid"})


def page(count: int, body: object = None, headers: Mapping[str, str] | None = None) -> Answer:
    """An answer holding `count` records."""
    return Answer(200, dict(headers or {}), body, tuple({"id": number} for number in range(count)))


def test_the_first_page_is_asked_by_its_number_and_size():
    way = PageNumber("page", size=100, size_param="per_page", first=0)

    assert way.start(ORDERS).params == {"status": "paid", "page": 0, "per_page": 100}


@pytest.mark.parametrize("first", [2, 1], ids=["full", "not-full"])
def test_the_first_page_is_followed_by_the_next_number_however_many_it_holds(first: int):
    way = PageNumber("page", size=2)

    following = way.next(way.start(ORDERS), page(first))

    assert following is not None and following.params == {"status": "paid", "page": 2}


def test_an_offset_moves_on_by_the_records_given():
    way = Offset("offset", size=100, size_param="limit")

    following = way.next(way.start(ORDERS), page(50))

    assert following is not None and following.params == {"status": "paid", "offset": 50, "limit": 100}


@pytest.mark.parametrize("way", [PageNumber("page", size=100), Offset("offset", size=100)], ids=["number", "offset"])
@pytest.mark.parametrize(("given", "is_last"), [(0, True), (1, False), (100, False)])
def test_only_an_empty_page_has_none_after_it(way: PageNumber | Offset, given: int, is_last: bool):
    assert (way.next(way.start(ORDERS), page(given)) is None) == is_last


def test_a_cursor_in_the_answer_is_sent_for_the_next_page():
    following = CursorIn("meta.next", "cursor").next(ORDERS, page(0, {"meta": {"next": "c-2"}}))

    assert following is not None and following.params == {"status": "paid", "cursor": "c-2"}


@pytest.mark.parametrize("body", [{}, {"next": None}, {"next": ""}, {"next": False}, []])
def test_an_answer_without_a_cursor_is_the_last(body: object):
    assert CursorIn("next", "cursor").next(ORDERS, page(1, body)) is None


def test_a_cursor_of_zero_is_a_cursor():
    following = CursorIn("next", "cursor").next(ORDERS, page(1, {"next": 0}))

    assert following is not None and following.params["cursor"] == 0


def test_the_link_headers_next_link_is_followed():
    header = '<https://shop.example.test/orders?page=1>; rel="prev", </orders?page=3>; rel="last next"'

    assert NextLink().next(ORDERS, page(1, headers={"link": header})) == Request(
        "https://shop.example.test/orders?page=3", {}
    )


def test_a_link_that_is_no_address_fails_naming_where_it_looked():
    with pytest.raises(Fail, match=r'^the link at "_links.next" is no address: name the place of the address itself'):
        NextLink("_links.next").next(ORDERS, page(1, {"_links": {"next": {"href": "/orders?page=2"}}}))


@pytest.mark.parametrize(
    "relation",
    [
        'rel = "next"',
        "REL=next",
        'rel="next prev"',
        'title="rel=prev"; rel=next',
        'title="Orders; rel=prev"; rel=next',
        "rel=next, </orders?page=9>; rel=last",
    ],
)
def test_a_next_link_is_found_however_its_relation_is_spaced_or_written(relation: str):
    header = f"</orders?page=2>; {relation}"

    assert NextLink().next(ORDERS, page(1, headers={"link": header})) == Request(
        "https://shop.example.test/orders?page=2", {}
    )


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"link": '<https://shop.example.test/orders?page=1>; rel="prev"'},
        {"link": '<https://shop.example.test/orders?page=1>; title="Orders; rel=next"; rel=prev'},
    ],
)
def test_an_answer_with_no_next_link_is_the_last(headers: dict[str, str]):
    assert NextLink().next(ORDERS, page(1, headers=headers)) is None


def test_a_link_in_the_answer_is_followed_from_where_it_was():
    assert NextLink("links.next").next(ORDERS, page(1, {"links": {"next": "?page=2"}})) == Request(
        "https://shop.example.test/orders?page=2", {}
    )


def test_a_link_after_a_redirect_is_followed_from_where_the_answer_came():
    answer = replace(page(1, {"links": {"next": "?page=2"}}), redirected_to="https://shop.example.test/v2/orders")

    assert NextLink("links.next").next(ORDERS, answer) == Request("https://shop.example.test/v2/orders?page=2", {})


@pytest.mark.parametrize("body", [{}, {"next": None}, {"next": 2}])
def test_an_answer_whose_place_holds_no_link_is_the_last(body: object):
    assert NextLink("next").next(ORDERS, page(1, body)) is None


def test_the_flows_own_function_gives_the_next_request():
    way = checked_pages(lambda request, answer: request.with_params(after=answer.records[-1]["id"]))

    following = way.next(way.start(ORDERS), page(2))

    assert following is not None and following.params == {"status": "paid", "after": 1}


def test_a_function_that_gives_no_request_is_refused():
    way = checked_pages(lambda request, answer: "/orders?page=2")  # pyright: ignore[reportArgumentType]  # no request

    with refused_as("next-not-a-request"):
        way.next(ORDERS, page(1))


def test_pages_that_are_no_way_are_refused_at_load():
    with refused_as("bad-pages"):
        checked_pages("page")  # pyright: ignore[reportArgumentType]  # no way


@pytest.mark.parametrize("size", [0, True, "100"])
def test_a_page_size_that_is_no_count_is_refused_at_load(size: object):
    with refused_as("bad-page-size"):
        PageNumber("page", size=size)  # pyright: ignore[reportArgumentType]  # what the test gives it
