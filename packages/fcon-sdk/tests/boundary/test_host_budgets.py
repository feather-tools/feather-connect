"""A budgeted task in the package host: its calls asked of the supervisor, and how a wait or a never ends it (call-budgets, design decisions 6 and 7).

A read, deliver or event-fetch frame that names a `budget` has the host's web client ask the
supervisor for calls (`calls` frames, answered in turn) before it calls the shop. A wait ends the
read, the fetch or the delivery's block `waiting`, with the budget, the time and the calls counted
since the last report; a never ends it lasting with its reason. A read whose source gives an
estimate sends it first. Every ending of a read or a block carries the calls counted, so the
supervisor gives back exactly what was not spent. Served in this process from frames written
ahead, as in `test_host`, against a local web API.
"""

import io
import textwrap
import threading
import uuid
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast

import pytest

from fcon_sdk.boundary.delivering import decode_outcomes, encode_changes
from fcon_sdk.boundary.frames import Frame, ProtocolError, read_frame, write_frame
from fcon_sdk.boundary.host import serve
from fcon_sdk.changes import Change
from fcon_sdk.values import JsonValue

SHOP = """
import fcon_sdk as fc

class ShopSettings(fc.Settings):
    base_url: str

class Shop(fc.Source):
    settings = ShopSettings

    def read(self, ctx, pos, partition=None):
        for page in (1, 2):
            for _ in range(3):
                ctx.http.request("GET", ctx.settings.base_url + "/orders")
            yield fc.Block([{"order_id": page}], cursor=page, last=page == 2)

    def fetch(self, ctx, keys):
        for key in keys:
            ctx.http.request("GET", ctx.settings.base_url + "/orders/" + key)
        yield fc.Block([{"order_id": int(key)} for key in keys], last=True)

orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Full(), budget="shop-api")
"""

ESTIMATING = """
class Estimating(Shop):
    def estimate_calls(self, ctx, pos, partition=None):
        return ESTIMATE

orders = fc.Dataset("orders", source=Estimating(), key="order_id", change=fc.Full(), budget="shop-api")
"""

CARELESS = """
class Careless(Shop):
    def read(self, ctx, pos, partition=None):
        try:
            ctx.http.request("GET", ctx.settings.base_url + "/orders")
        except Exception:
            pass
        yield fc.Block(last=True)

orders = fc.Dataset("orders", source=Careless(), key="order_id", change=fc.Full(), budget="shop-api")
"""

FAILING = """
class Failing(Shop):
    def read(self, ctx, pos, partition=None):
        ctx.http.request("GET", ctx.settings.base_url + "/orders", cost=2)
        raise fc.Retry(reason="the shop is busy")
        yield

orders = fc.Dataset("orders", source=Failing(), key="order_id", change=fc.Full(), budget="shop-api")
"""

STOCK = """
import fcon_sdk as fc
from fcon_sdk.testing import MemorySource

class StockSettings(fc.Settings):
    base_url: str

class Stock(fc.Destination):
    repeat_safe = "update_by_key"
    settings = StockSettings

    def write_each(self, ctx, change):
        ctx.http.request("GET", ctx.settings.base_url + "/stock/" + change.key)
        return fc.Outcome("applied")

orders = fc.Dataset("orders", source=MemorySource([], key="order_id"), key="order_id", change=fc.Full())
flow = fc.Flow("stock-sync", orders, to=[fc.Route(Stock("stock"), budget="shop-api")])
"""

MIDNIGHT = "2026-12-22T00:00:00+00:00"
ACK: dict[str, object] = {"type": "ack", "cancel": False}
WAIT: dict[str, object] = {"type": "calls", "wait": "shop-api", "until": MIDNIGHT}
NEVER: dict[str, object] = {"type": "calls", "never": "a read of 500 calls is over shop-api's 100 a day"}


def granted(calls: int, for_s: float = 30.0) -> dict[str, object]:
    return {"type": "calls", "granted": calls, "for_s": for_s}


class _Api(ThreadingHTTPServer):
    """The shop's web API: it counts the calls it answered."""

    answered: int = 0


class _Ok(BaseHTTPRequestHandler):
    """Answers every call 200, and counts it."""

    def do_GET(self) -> None:  # noqa: V105  # http.server calls it
        cast(_Api, self.server).answered += 1
        self.send_response(200)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:  # the base class's name
        """Keeps the test's output quiet."""


@pytest.fixture(scope="module")
def api_server() -> Iterator[_Api]:
    server = _Api(("127.0.0.1", 0), _Ok)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def api(api_server: _Api) -> _Api:
    api_server.answered = 0
    return api_server


type WritePackage = Callable[[str], str]


@pytest.fixture
def package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> WritePackage:
    """Writes a package module under a name of its own and gives the name."""
    monkeypatch.syspath_prepend(str(tmp_path))  # pyright: ignore[reportUnknownMemberType]  # pytest leaves its type open

    def write(code: str) -> str:
        name = f"shop_budgets_{uuid.uuid4().hex}"
        (tmp_path / f"{name}.py").write_text(textwrap.dedent(code), encoding="utf-8")
        return name

    return write


def settings(api: _Api) -> dict[str, object]:
    return {"environment": {"base_url": f"http://127.0.0.1:{api.server_address[1]}"}}


def read_task(module: str, api: _Api, **changes: object) -> dict[str, object]:
    task: dict[str, object] = {
        "type": "read",
        "package": "shop-flows",
        "contract": 1,
        "modules": [module],
        "dataset": "orders",
        "position": None,
        "settings": settings(api),
        "budget": "shop-api",
    }
    return task | changes


def deliver_task(module: str, api: _Api, **changes: object) -> tuple[dict[str, object], bytes]:
    task: dict[str, object] = {
        "type": "deliver",
        "package": "shop-flows",
        "contract": 1,
        "modules": [module],
        "route": "stock",
        "settings": settings(api),
        "delivery_id": "d-1",
        "block_no": 0,
        "partition": {"values": {}, "starts_at": None, "ends_at": None},
        "kind": "changes",
        "block_key": "d-1:0",
        "reverse": False,
        "budget": "shop-api",
    }
    changes_sent = [Change(f"{key}#0", "upsert", key, {"order_id": int(key)}, f"d-1:0:{key}") for key in "123"]
    return task | changes, encode_changes(changes_sent)


def host(*frames: dict[str, object] | tuple[dict[str, object], bytes]) -> list[dict[str, JsonValue]]:
    """Runs the host on these frames from the supervisor, and gives the headers of every frame it sent but its logs."""
    incoming = io.BytesIO()
    for frame in frames:
        header, body = frame if isinstance(frame, tuple) else (frame, b"")
        write_frame(incoming, header, body)
    incoming.seek(0)
    outgoing = io.BytesIO()
    serve(incoming, outgoing)
    outgoing.seek(0)
    sent: list[Frame] = list(iter(lambda: read_frame(outgoing), None))
    return [frame.header for frame in sent if frame.type != "log"]


def calls_and_ends(headers: list[dict[str, JsonValue]]) -> list[dict[str, JsonValue]]:
    """The calls asked, each block's calls, and the ending, in the order sent."""
    return [{"type": "block", "calls": header["calls"]} if header["type"] == "block" else header for header in headers]


class TestABudgetedRead:
    def test_it_asks_for_a_block_of_calls_before_its_first_call_and_reports_each_blocks_calls(
        self, package: WritePackage, api: _Api
    ) -> None:
        headers = host(read_task(package(SHOP), api), granted(50), ACK, ACK)

        assert calls_and_ends(headers) == [
            {"type": "calls", "want": 50, "cost": 1, "calls": 0},
            {"type": "block", "calls": 3},
            {"type": "block", "calls": 3},
            {"type": "end", "outcome": "done", "complete": True, "calls": 0},
        ]

    def test_a_read_without_a_budget_asks_for_no_calls(self, package: WritePackage, api: _Api) -> None:
        headers = host(read_task(package(SHOP), api, budget=None), ACK, ACK)

        assert [header["type"] for header in headers] == ["block", "block", "end"]

    def test_a_wait_ends_it_waiting_with_the_budget_its_time_and_the_calls_since_the_last_block(
        self, package: WritePackage, api: _Api
    ) -> None:
        headers = host(read_task(package(SHOP), api), granted(4), ACK, WAIT)

        assert calls_and_ends(headers) == [
            {"type": "calls", "want": 50, "cost": 1, "calls": 0},
            {"type": "block", "calls": 3},
            {"type": "calls", "want": 50, "cost": 1, "calls": 1},
            {"type": "end", "outcome": "waiting", "budget": "shop-api", "until": MIDNIGHT, "calls": 0},
        ]
        assert api.answered == 4

    def test_a_never_ends_it_lasting_with_the_reason(self, package: WritePackage, api: _Api) -> None:
        headers = host(read_task(package(SHOP), api), NEVER)

        assert headers[-1] == {
            "type": "end",
            "outcome": "lasting",
            "reason": "a read of 500 calls is over shop-api's 100 a day",
            "calls": 0,
        }
        assert api.answered == 0

    def test_package_code_catching_every_error_still_ends_waiting(self, package: WritePackage, api: _Api) -> None:
        headers = host(read_task(package(SHOP + CARELESS), api), WAIT)

        assert headers[-1]["outcome"] == "waiting"

    def test_an_error_ending_carries_the_calls_counted(self, package: WritePackage, api: _Api) -> None:
        headers = host(read_task(package(SHOP + FAILING), api), granted(50))

        assert (headers[-1]["outcome"], headers[-1]["calls"]) == ("passing", 2)

    def test_an_answer_other_than_calls_breaks_the_protocol(self, package: WritePackage, api: _Api) -> None:
        with pytest.raises(ProtocolError, match="calls were answered with ack"):
            host(read_task(package(SHOP), api), ACK)


class TestTheEstimate:
    def test_the_estimate_is_sent_before_the_first_call(self, package: WritePackage, api: _Api) -> None:
        module = package(SHOP + "ESTIMATE = 120\n" + ESTIMATING)

        headers = host(read_task(module, api), granted(0, 0), granted(50), ACK, ACK)

        assert headers[:2] == [
            {"type": "calls", "want": 0, "calls": 0, "estimate": 120},
            {"type": "calls", "want": 50, "cost": 1, "calls": 0},
        ]
        assert headers[-1]["outcome"] == "done"

    def test_calls_granted_with_the_estimate_pay_for_the_first_calls(self, package: WritePackage, api: _Api) -> None:
        module = package(SHOP + "ESTIMATE = 6\n" + ESTIMATING)

        headers = host(read_task(module, api), granted(6), ACK, ACK)

        assert [header["type"] for header in headers] == ["calls", "block", "block", "end"]

    def test_an_estimate_that_never_fits_fails_the_read_before_any_call(self, package: WritePackage, api: _Api) -> None:
        module = package(SHOP + "ESTIMATE = 500\n" + ESTIMATING)

        headers = host(read_task(module, api), NEVER)

        assert (headers[-1]["outcome"], headers[-1]["reason"]) == (
            "lasting",
            "a read of 500 calls is over shop-api's 100 a day",
        )
        assert api.answered == 0

    def test_a_source_that_gives_no_estimate_sends_none(self, package: WritePackage, api: _Api) -> None:
        module = package(SHOP + "ESTIMATE = None\n" + ESTIMATING)

        headers = host(read_task(module, api), granted(50), ACK, ACK)

        assert headers[0] == {"type": "calls", "want": 50, "cost": 1, "calls": 0}

    def test_an_estimate_that_is_not_a_count_is_the_codes_lasting_error(self, package: WritePackage, api: _Api) -> None:
        module = package(SHOP + "ESTIMATE = 'lots'\n" + ESTIMATING)

        end = host(read_task(module, api))[-1]

        assert (end["outcome"], str(end["reason"]).split(":")[0]) == ("lasting", "bad-estimate")

    def test_a_read_without_a_budget_is_never_asked_for_an_estimate(self, package: WritePackage, api: _Api) -> None:
        module = package(SHOP + "ESTIMATE = 'never asked'\n" + ESTIMATING)

        headers = host(read_task(module, api, budget=None), ACK, ACK)

        assert headers[-1]["outcome"] == "done"


class TestABudgetedFetch:
    def test_a_wait_mid_fetch_ends_the_read_waiting_not_its_batch_failed(
        self, package: WritePackage, api: _Api
    ) -> None:
        task = read_task(package(SHOP), api, fetch=["1", "2", "3"], fetch_batch_size=2)

        headers = host(task, granted(2), ACK, WAIT)

        assert calls_and_ends(headers) == [
            {"type": "calls", "want": 50, "cost": 1, "calls": 0},
            {"type": "block", "calls": 2},
            {"type": "calls", "want": 50, "cost": 1, "calls": 0},
            {"type": "end", "outcome": "waiting", "budget": "shop-api", "until": MIDNIGHT, "calls": 0},
        ]


class TestABudgetedDelivery:
    def test_its_outcomes_carry_the_calls_the_block_made(self, package: WritePackage, api: _Api) -> None:
        headers = host(deliver_task(package(STOCK), api), granted(50))

        assert [header["type"] for header in headers] == ["calls", "outcomes"]
        assert headers[1]["calls"] == 3

    def test_a_wait_ends_the_block_waiting_with_the_calls_it_made(self, package: WritePackage, api: _Api) -> None:
        headers = host(deliver_task(package(STOCK), api), granted(2), WAIT)

        assert headers[-1] == {"type": "end", "outcome": "waiting", "budget": "shop-api", "until": MIDNIGHT, "calls": 0}
        assert headers[-2] == {"type": "calls", "want": 50, "cost": 1, "calls": 2}

    def test_a_never_ends_the_block_lasting_with_the_reason(self, package: WritePackage, api: _Api) -> None:
        headers = host(deliver_task(package(STOCK), api), NEVER)

        assert (headers[-1]["outcome"], headers[-1]["reason"], headers[-1]["calls"]) == (
            "lasting",
            "a read of 500 calls is over shop-api's 100 a day",
            0,
        )

    def test_a_delivery_without_a_budget_asks_for_no_calls_and_still_reports_them(
        self, package: WritePackage, api: _Api
    ) -> None:
        task, body = deliver_task(package(STOCK), api, budget=None)
        incoming = io.BytesIO()
        write_frame(incoming, task, body)
        incoming.seek(0)
        outgoing = io.BytesIO()

        serve(incoming, outgoing)

        outgoing.seek(0)
        (outcomes,) = [frame for frame in iter(lambda: read_frame(outgoing), None) if frame.type != "log"]
        assert (outcomes.type, outcomes.header["calls"], len(decode_outcomes(outcomes.body).outcomes)) == (
            "outcomes",
            3,
            3,
        )
