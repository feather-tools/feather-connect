"""The kit's contract checks, and whole runs, against a small web API over the kit's own web client (issue #210).

`ShopApi` is an HTTP server of the test's own on 127.0.0.1: it holds orders, gives them a page at a
time, takes writes, and can lose an answer. Spec: http-connector, "Sending a record twice does no
harm", "A page that can't be read fails the read", "Only the API's 'not found' means a record is
gone"; design decision 8.
"""

import json
import threading
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

import pytest

import fcon_connector_http as http
import fcon_sdk as fc
from fcon_sdk.boundary.signing_in import KeySignIn
from fcon_sdk.changes import Fail
from fcon_sdk.connectors import Context
from fcon_sdk.engine.clock import ControlledClock
from fcon_sdk.engine.context import context_for
from fcon_sdk.testing import (
    EngineSettings,
    MemoryDestination,
    MemoryEngine,
    MemorySource,
    check_fetch,
    check_resend_after_crash,
    check_resend_after_retry,
    check_source_resumes,
)

PAGE = 2  # orders a page of the shop's holds
KEY = "shop-key-0001"
SEARCH = http.SearchFirst("/orders?number={key}", records="orders", key="number")


class ShopApi:
    """The test's shop: its orders by id, its calls, and what it does wrong."""

    def __init__(self) -> None:
        self.orders: dict[str, dict[str, Any]] = {}
        self.created: dict[str, str] = {}  # the id made for each idempotency key and external id
        self.calls: list[tuple[str, str]] = []
        self.keys: list[str | None] = []
        self.loses_answers = 0
        self.links_to: str | None = None  # the next page its list names
        self.sends_to: str | None = None  # where its list redirects
        self.unlisted: set[str] = set()  # orders it holds that its list leaves out

    def answer(self, method: str, target: str, headers: dict[str, str], body: dict[str, Any]) -> tuple[int, object]:
        """What the shop answers a call with, done now."""
        path, query = urlsplit(target).path, dict(parse_qsl(urlsplit(target).query))
        self.calls.append((method, target))
        self.keys.append(headers.get("x-api-key"))
        if method == "POST":
            return 201, self._create(headers, body)
        if path == "/orders":
            return 200, {"orders": self._listed(query), "orders_next": self.links_to}
        order_id = unquote(path.rpartition("/")[2])
        if method == "PUT":
            self.orders[order_id] = body
        if order_id not in self.orders:
            return 404, {"message": "no such order"}
        return 200, self.orders.pop(order_id) if method == "DELETE" else self.orders[order_id]

    def _create(self, headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
        """The order made of the body, or the one made before under the same key or external id."""
        same = headers.get("idempotency-key") or body.get("ref")
        api_id = self.created.get(str(same)) if same else None
        if api_id is None:
            api_id = f"S-{len(self.orders) + 1}"
            self.orders[api_id] = {**body, "id": api_id, "number": body["id"]}
            self.created[str(same)] = api_id
        return self.orders[api_id]

    def _listed(self, query: dict[str, str]) -> list[dict[str, Any]]:
        """The orders a search or a page asks for."""
        found = [each for key, each in sorted(self.orders.items()) if key not in self.unlisted]
        if "number" in query:
            return [each for each in found if str(each["number"]) == query["number"]]
        start = (int(query.get("page", 1)) - 1) * PAGE
        return found[start : start + PAGE]

    def numbers(self) -> list[object]:
        """The number each order it holds was sent under, one for each copy."""
        return [each.get("number", each["id"]) for each in self.orders.values()]


@pytest.fixture
def shop() -> Iterator[tuple[ShopApi, str]]:
    """The shop and its address, answering until the test ends."""
    api = ShopApi()

    class Handler(BaseHTTPRequestHandler):
        def _handle(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body: dict[str, Any] = json.loads(self.rfile.read(length)) if length else {}
            status, value = api.answer(self.command, self.path, {k.lower(): v for k, v in self.headers.items()}, body)
            if api.loses_answers and self.command != "GET":
                api.loses_answers -= 1
                self.close_connection = True
                return
            text = json.dumps(value).encode()
            self.send_response(302 if api.sends_to else status)
            if api.sends_to:
                self.send_header("Location", api.sends_to)
            self.send_header("Content-Length", str(len(text)))
            self.end_headers()
            self.wfile.write(text)

        do_GET = do_POST = do_PUT = do_DELETE = _handle

        def log_message(self, format: str, *args: object) -> None:
            """Logs nothing: a test reads `api.calls`."""

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        yield api, f"http://127.0.0.1:{server.server_address[1]}"
        server.shutdown()
        thread.join()


def by_key(address: str) -> KeySignIn:
    """The sign-in of a side at `address` that sends the shop's key, over plain http as in development."""
    return KeySignIn(
        secret=KEY, header="X-Api-Key", side="read", connection="shop-api", origin=address, allow_http=True
    )


def signed_in(connector: fc.Source | fc.Destination, address: str) -> Context:
    """The connector's `ctx` as a local run hands it: its side at `address`, signed in with a key."""
    clock = ControlledClock(datetime(2026, 12, 26, 12, tzinfo=UTC))
    return context_for(connector, "orders", clock, {"orders": {"base_url": address}}, {}, by_key(address))


def stream(**options: object) -> fc.Source:
    """The shop's orders as a flow binds them, a page at a time."""
    return http.package.stream(
        "records",
        connection="shop-api",
        path="/orders",
        records="orders",
        key="id",
        pages=http.PageNumber("page", size=PAGE),
        one="/orders/{key}",
        **options,
    )


def orders(*numbers: int) -> dict[str, dict[str, Any]]:
    """Orders as the shop holds them, each changed an hour after the one before."""
    return {str(each): {"id": str(each), "updated_at": f"2026-12-26T0{each}:00:00Z"} for each in numbers}


def test_a_read_resumes_from_every_position_it_gave_without_losing_a_record(shop: tuple[ShopApi, str]):
    api, address = shop
    api.orders = orders(1, 2, 3, 4, 5)
    source = stream(changed=http.ChangedSince("since", field="updated_at"))

    check_source_resumes(source, key="id", ctx=signed_in(source, address))


def test_a_fetched_record_is_as_it_is_read(shop: tuple[ShopApi, str]):
    api, address = shop
    api.orders = orders(1, 2, 3)
    source = stream()

    check_fetch(source, key="id", missing="9", ctx=signed_in(source, address))


@pytest.mark.parametrize(
    "options",
    [
        {"set": http.Call("PUT", "/orders/{key}"), "repeat": http.SetById()},
        {"create": http.Call("POST", "/orders"), "repeat": http.IdempotencyKey()},
        {"create": http.Call("POST", "/orders"), "repeat": http.ExternalId("ref")},
        {"create": http.Call("POST", "/orders"), "repeat": SEARCH},
    ],
    ids=["set-by-id", "idempotency-key", "external-id", "search-first"],
)
@pytest.mark.parametrize("check", [check_resend_after_crash, check_resend_after_retry])
def test_a_record_sent_again_is_at_the_api_once(shop: tuple[ShopApi, str], options: dict[str, object], check: Any):
    api, address = shop
    destination = http.package.operation("records", connection="shop-api", key="id", **options)
    records: Sequence[dict[str, object]] = [{"id": 1003, "total": 5}, {"id": 1004, "total": 6}, {"id": 1005}]

    check(destination, records, api.numbers, key="id", ctx=signed_in(destination, address))


def test_a_path_that_finds_no_order_deletes_none(shop: tuple[ShopApi, str]):
    api, address = shop
    api.orders = orders(1, 2)
    source = http.package.stream(
        "records", connection="shop-api", path="/orders", records="orders", key="id", one="/ordres/of/{key}/now"
    )

    with pytest.raises(Fail, match=r"^the path for one record, /ordres/of/\{key\}/now, finds none"):
        list(source.fetch(signed_in(source, address), ["2"]))


def test_every_call_carries_the_sides_key(shop: tuple[ShopApi, str]):
    api, address = shop
    source = stream()

    list(source.read(signed_in(source, address), None))

    assert api.keys == [KEY]


def test_a_redirect_off_the_sides_address_is_never_followed(shop: tuple[ShopApi, str]):
    api, address = shop
    api.sends_to = "http://elsewhere.example.test/orders"
    source = stream()

    with pytest.raises(Fail, match="only to the side's base address, not http://elsewhere.example.test"):
        list(source.read(signed_in(source, address), None))


def test_a_next_link_off_the_sides_address_is_never_followed(shop: tuple[ShopApi, str]):
    api, address = shop
    api.links_to = "http://elsewhere.example.test/orders"
    source = http.package.stream(
        "records",
        connection="shop-api",
        path="/orders",
        records="orders",
        key="id",
        pages=http.NextLink("orders_next"),
    )

    with pytest.raises(Fail, match="only to the side's base address"):
        list(source.read(signed_in(source, address), None))

    assert len(api.calls) == 1


def test_a_missing_order_is_asked_for_and_deleted_only_when_not_there_and_a_marked_one_deleted(
    shop: tuple[ShopApi, str],
):
    api, address = shop
    api.orders = {
        str(each): {"id": each, "state": "paid"} for each in range(1, 11)
    }  # two deletes in ten: under the cap
    source, copies = stream(deleted=http.Marked("state", "archived")), MemoryDestination("copies")
    flow = fc.Flow("orders-in", fc.Dataset("orders", source), to=[copies])
    engine = MemoryEngine(
        settings=EngineSettings(values={"orders": {"base_url": address}}, sign_ins={"orders": by_key(address)})
    )
    engine.run(flow)

    del api.orders["1"]
    api.orders["2"]["state"] = "archived"
    api.unlisted = {"4"}  # the list leaves it out, its own path still finds it
    engine.run(flow)

    assert sorted(copies.records) == sorted(f"{each}#0" for each in range(3, 11))
    assert {("GET", "/orders/1"), ("GET", "/orders/4")} <= set(api.calls)


def test_a_missing_order_of_a_list_with_no_path_for_one_record_is_kept(shop: tuple[ShopApi, str]):
    api, address = shop
    api.orders = {str(each): {"id": each} for each in (1, 2)}
    source = http.package.stream("records", connection="shop-api", path="/orders", records="orders", key="id")
    copies = MemoryDestination("copies")
    flow = fc.Flow("orders-in", fc.Dataset("orders", source), to=[copies])
    engine = MemoryEngine(
        settings=EngineSettings(values={"orders": {"base_url": address}}, sign_ins={"orders": by_key(address)})
    )
    engine.run(flow)

    del api.orders["1"]
    engine.run(flow)

    assert sorted(copies.records) == ["1#0", "2#0"]


@pytest.mark.parametrize("repeat", [http.IdempotencyKey(), http.ExternalId("ref"), SEARCH])
def test_an_order_whose_answer_was_lost_is_created_once_then_updated(shop: tuple[ShopApi, str], repeat: object):
    api, address = shop
    api.loses_answers = 1
    writer = http.package.operation(
        "records",
        connection="shop-api",
        key="id",
        create=http.Call("POST", "/orders"),
        update=http.Call("PUT", "/orders/{id}"),
        repeat=repeat,
    )
    held = MemorySource([{"id": 1003, "total": 50, "at": 1}], key="id", cursor="at")
    orders_out = fc.Dataset("orders", held, key="id", change=fc.Cursor("at"))
    flow = fc.Flow("orders-out", orders_out, to=[fc.Route(writer, name="shop")])
    engine = MemoryEngine(
        settings=EngineSettings(values={"shop": {"base_url": address}}, sign_ins={"shop": by_key(address)})
    )

    assert [each.state for each in engine.run(flow).deliveries("shop")] == ["applied"]
    assert (list(api.orders), api.orders["S-1"]["total"]) == (["S-1"], 50)

    held.put({"id": 1003, "total": 60, "at": 2})
    engine.run(flow)

    assert (list(api.orders), api.orders["S-1"]["total"]) == (["S-1"], 60)
