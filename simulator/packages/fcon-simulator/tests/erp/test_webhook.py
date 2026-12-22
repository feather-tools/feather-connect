"""Tests of the webhook: price changes pushed to the hub (design decision 7, A7, Threats; task 3.9).

A price added or changed is pushed once, in the background, as JSON with `X-Fcon-Source:
erp-1`, to the address FCON_SIMULATOR_ERP_1_WEBHOOK_URL gives; each push is an event with
the hub's answer. Nothing is pushed for a product or a deleted price. With no address, the event
says it was not sent. An address that is not a usable http or https address refuses the start.
"""

import json
import socket
import threading
import time
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from shop_system import START, Clock

from fcon_simulator import background
from fcon_simulator.command import run
from fcon_simulator.erp import erp_system, system
from fcon_simulator.erp.webhook import hub_address, post_json
from fcon_simulator.kit import Event, SettingsError, SystemState

HUB = "http://127.0.0.1:9/webhooks/erp-1"  # never called: the tests' sender stands in for it
SETTING = "FCON_SIMULATOR_ERP_1_WEBHOOK_URL"
WAIT_S = 5.0
REFUSAL = (
    f"error: {SETTING} is not a usable http or https address: it needs a host, a port from 1 to 65535 if it names"
    " one, and no user name, password, space, control character or non-ASCII path."
)


class FakeHub:
    """A sender that keeps what it is given and answers as the hub would."""

    def __init__(self, answer: str = "202 Accepted") -> None:
        self.answer = answer
        self.pushes: list[tuple[str, dict[str, object], Mapping[str, str]]] = []

    def __call__(self, url: str, body: bytes, headers: Mapping[str, str]) -> str:
        self.pushes.append((url, json.loads(body), headers))
        return self.answer


@pytest.fixture
def hub() -> FakeHub:
    return FakeHub()


@pytest.fixture
def pushing(hub: FakeHub, clock: Clock) -> SystemState:
    state = SystemState(erp_system({SETTING: HUB}, send=hub), clock=clock)
    state.system.routes(state)  # as the app does when it mounts the system
    return state


def events_within(state: SystemState, count: int) -> list[Event]:
    deadline = time.monotonic() + WAIT_S
    while len(state.events()) < count:
        assert time.monotonic() < deadline, f"not {count} events within {WAIT_S} s: {state.events()}"
        time.sleep(0.01)
    return state.events()


def test_a_price_changed_is_pushed_to_the_hub(pushing: SystemState, hub: FakeHub):
    pushing.change("prices", "0000001001", {"ConditionRateValue": "359.00"})

    events_within(pushing, 1)
    url, body, headers = hub.pushes[0]
    assert url == HUB
    assert body == {
        "event": "price.changed",
        "condition_record": "0000001001",
        "material": "FG-1001",
        "amount": "359.00",
        "currency": "INR",
        "valid_from": "2026-01-01",
        "valid_to": "2029-12-31",
        "changed_at": START.isoformat(),
    }
    assert headers == {"Content-Type": "application/json", "X-Fcon-Source": "erp-1"}


def test_each_push_is_an_event_with_the_hub_answer(pushing: SystemState):
    pushing.change("prices", "0000001001", {"ConditionRateValue": "359.00"})

    assert events_within(pushing, 1) == [Event(START, "price.changed", "0000001001", "202 Accepted")]


def test_a_price_added_is_pushed_too(pushing: SystemState, hub: FakeHub):
    pushing.add("prices", {**pushing.entry("prices", "0000001002"), "ConditionRecord": "0000002001"})

    assert [event.key for event in events_within(pushing, 1)] == ["0000002001"]


def test_a_product_change_or_a_price_deleted_pushes_nothing(pushing: SystemState, hub: FakeHub):
    pushing.change("products", "FG-1001", {"ProductDescription": "Espresso machine, dual boiler"})
    pushing.delete("prices", "0000001002")
    pushing.change("prices", "0000001001", {"ConditionRateValue": "359.00"})  # a push to wait for

    events_within(pushing, 1)
    assert [body["condition_record"] for _url, body, _headers in hub.pushes] == ["0000001001"]


def test_a_push_the_hub_refuses_is_an_event_with_its_answer(clock: Clock):
    state = SystemState(erp_system({SETTING: HUB}, send=FakeHub("500 Internal Server Error")), clock=clock)
    state.system.routes(state)

    state.change("prices", "0000001001", {"ConditionRateValue": "359.00"})

    assert events_within(state, 1)[0].answer == "500 Internal Server Error"


def test_with_no_hub_address_a_change_is_an_event_not_sent(state: SystemState):
    state.system.routes(state)

    state.change("prices", "0000001001", {"ConditionRateValue": "359.00"})

    assert state.events() == [Event(START, "price.changed", "0000001001", "not sent: no hub address")]


def test_a_system_built_again_on_one_state_tells_each_change_once(state: SystemState):
    state.system.app(state)
    state.system.app(state)

    state.change("prices", "0000001001", {"ConditionRateValue": "359.00"})

    assert len(state.events()) == 1


def test_a_push_past_the_waiting_limit_is_an_event_not_sent(pushing: SystemState, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(background, "MAX_WAITING", 0)

    pushing.change("prices", "0000001001", {"ConditionRateValue": "359.00"})

    assert pushing.events()[0].answer == "not sent: too many waiting"


@pytest.mark.parametrize(
    "address",
    [
        "file:///etc/passwd",
        "ftp://hub.example/x",
        "http://",
        "hub.example/webhooks",
        "http://hub:invalid/events",
        "http://hub:70000/events",
        "http://[hub/events",
        "http://hub:8080/x?token=se cret",
        "http://hub:8080/x\nHost: elsewhere",
        "http://hub:0/events",
        "http://user:pw@hub/events",
        "http://hub:8080/p\u00e4?token=x",
    ],
    ids=[
        "file",
        "ftp",
        "no-host",
        "no-scheme",
        "port-not-a-number",
        "port-out-of-range",
        "unclosed-bracket",
        "space-inside",
        "newline-inside",
        "port-zero",
        "user-and-password",
        "non-ascii-path",
    ],
)
def test_an_address_that_is_not_a_usable_http_or_https_address_refuses_the_start(address: str):
    with pytest.raises(SettingsError) as refused:
        erp_system({SETTING: address})

    assert refused.value.text() == (
        f"{REFUSAL}\n  Set it to the hub's webhook address, such as http://127.0.0.1:8080/webhooks/erp-1, or unset it."
    )


def test_the_command_refuses_to_start_with_such_an_address(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setenv(SETTING, "file:///etc/passwd")

    code = run({"FCON_SIMULATOR_SYSTEMS": "erp-1"}, lambda app, settings: None)

    assert (code, capsys.readouterr().err.splitlines()[0]) == (2, REFUSAL)


def test_the_entry_point_reads_the_address_from_the_environment(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(SETTING, "")

    assert system().name == "erp-1"


# -- the sender, against a receiver on this machine ------------------------------------------


type Receiver = Callable[..., str]
POSTS_RECEIVED: list[str] = []  # the addresses the receivers were posted to, in order


@pytest.fixture
def receiver() -> Iterator[Receiver]:
    """A receiver on a free port of 127.0.0.1 answering each POST with the status a test asks; its address maker.

    `receiver(status, location)` also answers a `Location` header (a redirect) when one is given.
    """
    servers: list[ThreadingHTTPServer] = []
    POSTS_RECEIVED.clear()

    def address(status: int, location: str | None = None) -> str:
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                self.rfile.read(int(self.headers["Content-Length"]))
                POSTS_RECEIVED.append(self.path)
                self.send_response(status)
                if location is not None:
                    self.send_header("Location", location)
                self.send_header("Content-Length", "0")
                self.end_headers()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}/webhooks/erp-1"

    yield address
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(
    ("status", "answer"), [(202, "202 Accepted"), (500, "500 Internal Server Error"), (599, "599")]
)
def test_the_sender_answers_with_the_hub_status_and_phrase(receiver: Receiver, status: int, answer: str):
    assert post_json(receiver(status), b"{}", {"Content-Type": "application/json"}) == answer


@pytest.mark.parametrize(("status", "answer"), [(302, "302 Found"), (307, "307 Temporary Redirect")])
def test_the_sender_does_not_follow_a_redirect(receiver: Receiver, status: int, answer: str):
    elsewhere = receiver(202).replace("/webhooks/erp-1", "/elsewhere")

    assert post_json(receiver(status, elsewhere), b"{}", {}) == answer
    assert POSTS_RECEIVED == ["/webhooks/erp-1"]


def test_the_sender_uses_no_proxy_setting(receiver: Receiver, monkeypatch: pytest.MonkeyPatch):
    with socket.socket() as closed:  # a proxy that is not there: a push through it would fail
        closed.bind(("127.0.0.1", 0))
        proxy = f"http://127.0.0.1:{closed.getsockname()[1]}"
    for name in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, proxy)
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    urllib.request.install_opener(None)  # so an opener built with the defaults would read them now

    assert post_json(receiver(202), b"{}", {}) == "202 Accepted"


def test_the_sender_says_when_the_hub_cannot_be_reached():
    with socket.socket() as closed:  # a port taken and let go: nothing listens there
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]

    assert post_json(f"http://127.0.0.1:{port}/webhooks/erp-1", b"{}", {}).startswith("failed: ")


def test_the_sender_says_an_address_it_cannot_use_without_showing_it():
    assert post_json("http://127.0.0.1:9/x?token=se cret", b"{}", {}) == "failed: the address cannot be used"


def test_the_sender_says_when_the_hub_answer_cannot_be_read():
    with socket.socket() as listening:  # a receiver that answers a line that is not HTTP
        listening.bind(("127.0.0.1", 0))
        listening.listen()

        def answer_nonsense() -> None:
            connection, _ = listening.accept()
            with connection:
                connection.recv(65536)
                connection.sendall(b"not http\r\n\r\n")

        threading.Thread(target=answer_nonsense, daemon=True).start()
        address = f"http://127.0.0.1:{listening.getsockname()[1]}/webhooks/erp-1"

        assert post_json(address, b"{}", {}) == "failed: the hub's answer cannot be read"


def test_a_non_ascii_host_is_a_usable_address():
    assert (
        hub_address({SETTING: "http://h\u00fcb.example:8080/webhooks/erp-1"})
        == "http://h\u00fcb.example:8080/webhooks/erp-1"
    )
