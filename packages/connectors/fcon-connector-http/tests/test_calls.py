"""A call to the API: its address, a key in its path, what is sent, and no answer at all (issue #210).

Spec: http-connector; design.md, Threats (a record's key never changes the path).
"""

from datetime import UTC, date, datetime
from decimal import Decimal
from http.client import RemoteDisconnected
from urllib.parse import quote

import pytest

from fcon_connector_http.calls import (
    Api,
    body_of,
    checked_key_path,
    checked_path,
    filled,
    with_params,
)
from fcon_connector_http.refusals import SetAside
from fcon_sdk.changes import Retry

from .conftest import BASE_URL, Call, FakeContext, FakeWeb, MakeContext, answer_of, refused_as, side


@pytest.mark.parametrize("key", ["../admin", "a/b", "a?b=c", "a b", "å", "a%2Fb", "#1"])
def test_a_key_goes_in_a_path_escaped_whole(key: str):
    assert filled("/orders/{key}/lines", "{key}", key) == f"/orders/{quote(key, safe='')}/lines"


@pytest.mark.parametrize("key", ["", ".", "..", "\ud800"], ids=["empty", "dot", "dots", "no-character"])
def test_a_key_that_would_name_another_path_is_refused(key: str):
    with pytest.raises(SetAside, match=r"^its key can't be put in a path: it is empty, only dots, or not text$"):
        filled("/orders/{key}", "{key}", key)


def test_a_key_that_reads_as_a_place_is_not_filled_again():
    assert filled(filled("/shops/{key}/orders/{id}", "{key}", "{id}"), "{id}", "S-1") == "/shops/%7Bid%7D/orders/S-1"


def test_parameters_are_escaped_and_spelled_as_json_spells_them():
    spelled = with_params("/orders", {"status": "a b", "open": True, "ids": [1, 2]})

    assert spelled == "/orders?status=a+b&open=true&ids=1&ids=2"


def test_parameters_join_those_the_path_has():
    assert with_params("/orders?expand=lines", {"page": 2}) == "/orders?expand=lines&page=2"


def test_an_address_without_parameters_is_left_as_it_is():
    assert with_params("/orders", {}) == "/orders"


@pytest.mark.parametrize("base_url", [BASE_URL, f"{BASE_URL}/"], ids=["plain", "ending-in-a-slash"])
def test_a_path_is_called_under_the_sides_address(base_url: str):
    ctx = FakeContext(side(base_url), FakeWeb(lambda _: answer_of([])))

    Api(ctx.ctx).get(Api(ctx.ctx).url("/orders"))

    assert ctx.http.calls == [Call("GET", f"{BASE_URL}/orders", {"Accept": "application/json"}, None)]


def test_a_write_sends_its_json_and_its_headers(context: MakeContext):
    ctx = context(lambda _: answer_of({}))

    Api(ctx.ctx).send("PUT", "/orders/1", b"{}", {"Idempotency-Key": "k"})

    assert ctx.http.calls == [
        Call(
            "PUT",
            f"{BASE_URL}/orders/1",
            {"Accept": "application/json", "Content-Type": "application/json", "Idempotency-Key": "k"},
            b"{}",
        )
    ]


@pytest.mark.parametrize("err", [RemoteDisconnected("closed"), OSError("reset")], ids=["no-answer", "reset"])
def test_a_call_cut_off_may_be_tried_again(context: MakeContext, err: Exception):
    def cut_off(_: Call):
        raise err

    with pytest.raises(Retry) as raised:
        Api(context(cut_off).ctx).send("POST", "/orders")

    assert raised.value.reason == f"POST got no answer: {type(err).__name__}"


def test_a_body_spells_decimals_exactly_and_times_in_iso_8601():
    record = {
        "price": Decimal("135.00"),
        "at": datetime(2026, 12, 26, 10, tzinfo=UTC),
        "lines": [{"day": date(2026, 12, 26)}],
        "note": None,
    }

    assert body_of(record) == (
        b'{"price":135.00,"at":"2026-12-26T10:00:00+00:00","lines":[{"day":"2026-12-26"}],"note":null}'
    )


@pytest.mark.parametrize("value", [Decimal("NaN"), {1, 2}], ids=["not-a-number", "a-set"])
def test_a_record_json_cannot_spell_is_refused(value: object):
    with pytest.raises(SetAside, match="can't be written as JSON"):
        body_of({"price": value})


@pytest.mark.parametrize(
    "path",
    ["orders", "https://shop.example.test/orders", "//elsewhere.test/orders", "/orders#top", "/or ders", None],
    ids=["no-slash", "an-address", "another-host", "a-fragment", "a-space", "nothing"],
)
def test_a_path_that_is_not_under_the_address_is_refused_at_load(path: object):
    with refused_as("bad-path"):
        checked_path("path", path)


@pytest.mark.parametrize("path", ["/orders", "/orders/{id}"])
def test_a_path_for_one_record_must_say_where_the_key_goes(path: str):
    with refused_as("path-without-key"):
        checked_key_path("one", path)
