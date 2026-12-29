"""The shared web client's signed-in calls (spec: oauth2-sign-in; oauth2-tokens design decision 7).

A signed-in call carries the side's access token as `Authorization: <scheme> <token>`, goes
only to the side's base address's origin over https (plain http only with the development
setting), follows no redirect to another origin, and turns a 401 into `TokenRejected`. The
other ways an operator may choose are tested in test_signed_in_by_choice.py. The tests call two local web APIs: the side's, and another one that must never be sent anything.
"""

import threading
from collections.abc import Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import cast

import pytest

from fcon_sdk.boundary.signing_in import SignIn, TokenRejected, sign_in_of_task
from fcon_sdk.boundary.web import CallMeter, PassingAnswer, RedirectedElsewhere, WebClient, origin_of
from fcon_sdk.changes import Fail, Retry
from fcon_sdk.errors import FlowCodeError

TOKEN = "acc3ss-t0k3n"
# What a broken system may give as the address of a redirect.
NOWHERE = [
    "http://[shop/x",
    "http://shop.test:port/x",
    "http://shop.test:99999999/x",
    "http://shop test/x",
    "https:///x",
    "mailto:shop@shop.test",
    "ftp://shop.test/x",
]


class _Api(ThreadingHTTPServer):
    """A local web API: it keeps each request's path and Authorization header, and answers as the path says."""

    asked: list[tuple[str, str | None]]
    elsewhere: str = ""


class _Answers(BaseHTTPRequestHandler):
    """`/ok` answers 200, `/status/<n>` that status, `/away` redirects to the other API, `/here` to `/ok`.

    `/here/<n>` redirects to `/ok` with that status, `/moved/<n>` to `/status/<n>`, and `/to/<n>` to `NOWHERE[n]`.
    """

    def _answer(self) -> None:
        server = cast(_Api, self.server)
        server.asked.append((self.path, self.headers.get("Authorization")))
        self.rfile.read(int(self.headers.get("Content-Length") or 0))  # a body left unread resets the socket on Windows
        place, _, number = self.path.removeprefix("/").partition("/")
        if place in ("here", "away", "moved", "to"):
            nowhere = NOWHERE[int(number)] if place == "to" else ""
            to = {"here": "/ok?key=k3y", "away": f"{server.elsewhere}/ok", "moved": f"/status/{number}", "to": nowhere}
            self.send_response(int(number) if place == "here" and number else 302)
            self.send_header("Location", to[place])
            self.end_headers()
            return
        status = int(self.path.rsplit("/", 1)[1]) if self.path.startswith("/status/") else 200
        self.send_response(status)
        self.end_headers()
        self.wfile.write(b"answer")

    def do_GET(self) -> None:  # noqa: V105  # http.server calls it
        self._answer()

    def do_PUT(self) -> None:  # noqa: V105  # http.server calls it
        self._answer()

    def do_POST(self) -> None:  # noqa: V105  # http.server calls it
        self._answer()

    def log_message(self, format: str, *args: object) -> None:  # the base class's name
        """Keeps the test's output quiet."""


@dataclass
class Api:
    """A local web API a test calls, and what it was asked."""

    server: _Api

    @property
    def address(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    @property
    def asked(self) -> list[tuple[str, str | None]]:
        return self.server.asked


def _serve() -> _Api:
    server = _Api(("127.0.0.1", 0), _Answers)
    server.asked = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture(scope="module")
def servers() -> Iterator[tuple[_Api, _Api]]:
    """The side's web API, and another one, for the module's tests."""
    side, other = _serve(), _serve()
    side.elsewhere = Api(other).address
    yield side, other
    for server in (side, other):
        server.shutdown()
        server.server_close()


@pytest.fixture
def apis(servers: tuple[_Api, _Api]) -> tuple[Api, Api]:
    """The side's web API, and another one, asked nothing yet."""
    for server in servers:
        server.asked.clear()
    return Api(servers[0]), Api(servers[1])


def client(api: Api, *, allow_http: bool = True, meter: CallMeter | None = None) -> WebClient:
    return WebClient(SignIn(TOKEN, "Shop-oauthtoken", origin_of(api.address), allow_http=allow_http), meter=meter)


@pytest.mark.parametrize(
    ("url", "origin"),
    [
        ("https://pos.example.test/api/v1", "https://pos.example.test"),
        ("HTTPS://POS.Example.Test:8443/api", "https://pos.example.test:8443"),
        ("http://127.0.0.1:9000", "http://127.0.0.1:9000"),
    ],
)
def test_an_addresss_origin_is_its_scheme_host_and_port(url: str, origin: str):
    assert origin_of(url) == origin


def test_a_signed_in_call_sends_the_access_token_after_its_scheme(apis: tuple[Api, Api]):
    side, _ = apis

    answer = client(side).signed_in("GET", f"{side.address}/ok")

    assert (answer.status, side.asked) == (200, [("/ok", f"Shop-oauthtoken {TOKEN}")])


def test_a_signed_in_call_takes_a_body_and_headers(apis: tuple[Api, Api]):
    side, _ = apis

    answer = client(side).signed_in(
        "PUT", f"{side.address}/ok", headers={"Content-Type": "application/json"}, body=b"{}"
    )

    assert answer.status == 200


def test_a_signed_in_call_is_counted(apis: tuple[Api, Api]):
    side, _ = apis
    meter = CallMeter()
    signed = client(side, meter=meter)

    signed.signed_in("GET", f"{side.address}/ok")

    assert meter.take() == 1


def test_a_signed_in_call_to_another_address_is_refused_sending_nothing(apis: tuple[Api, Api]):
    side, other = apis

    with pytest.raises(Fail, match="a signed-in call may go only to the side's base address"):
        client(side).signed_in("GET", f"{other.address}/ok")

    assert other.asked == []


def test_a_signed_in_call_over_plain_http_is_refused_unless_for_development(apis: tuple[Api, Api]):
    side, _ = apis

    with pytest.raises(Fail, match="a signed-in call must use https"):
        client(side, allow_http=False).signed_in("GET", f"{side.address}/ok")

    assert side.asked == []


def test_a_redirect_to_another_address_is_refused(apis: tuple[Api, Api]):
    side, other = apis

    with pytest.raises(Fail, match="a signed-in call may go only to the side's base address"):
        client(side).signed_in("GET", f"{side.address}/away")

    assert other.asked == []


def test_a_redirect_within_the_base_address_is_followed(apis: tuple[Api, Api]):
    side, _ = apis

    answer = client(side).signed_in("GET", f"{side.address}/here")

    assert (answer.status, [path for path, _ in side.asked]) == (200, ["/here", "/ok?key=k3y"])


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("method", ["POST", "PUT"])
def test_a_write_redirected_fails_and_is_never_turned_into_a_read(apis: tuple[Api, Api], method: str, status: int):
    side, _ = apis

    with pytest.raises(Fail) as failed:
        client(side).signed_in(method, f"{side.address}/here/{status}", body=b"{}")

    assert failed.value.reason == (
        f"{method} 127.0.0.1 answered {status}: the address redirects writes to {side.address}/ok, "
        "and a redirected write is not sent again: set the address it redirects to"
    )
    assert [path for path, _ in side.asked] == [f"/here/{status}"]


def test_a_redirect_to_another_address_says_that_the_side_answered(apis: tuple[Api, Api]):
    side, _ = apis

    with pytest.raises(RedirectedElsewhere):
        client(side).signed_in("GET", f"{side.address}/away")


@pytest.mark.parametrize("nowhere", range(len(NOWHERE)), ids=NOWHERE)
@pytest.mark.parametrize("method", ["GET", "PUT"])
@pytest.mark.parametrize("is_signed_in", [True, False], ids=["signed-in", "plain"])
def test_a_redirect_to_no_web_address_fails_and_is_not_tried_again(
    apis: tuple[Api, Api], *, is_signed_in: bool, method: str, nowhere: int
):
    side, _ = apis
    call = client(side).signed_in if is_signed_in else client(side).request

    with pytest.raises(RedirectedElsewhere) as failed:
        call(method, f"{side.address}/to/{nowhere}")

    assert failed.value.reason == (
        f"{method} 127.0.0.1 answered 302: it redirects to what is no web address, so nothing was sent there"
    )


def test_a_redirect_that_names_no_address_is_an_answer(apis: tuple[Api, Api]):
    side, _ = apis

    assert client(side).signed_in("GET", f"{side.address}/status/302").status == 302


@pytest.mark.parametrize(
    ("path", "is_redirected"),
    [("/ok", False), ("/here", True), ("/status/404", False), ("/moved/404", True)],
)
def test_an_answer_says_whether_it_came_after_a_redirect(apis: tuple[Api, Api], path: str, is_redirected: bool):
    side, _ = apis

    assert client(side).signed_in("GET", f"{side.address}{path}").is_redirected is is_redirected


@pytest.mark.parametrize(
    ("path", "answered_at"), [("/ok", None), ("/here", "/ok?key=k3y"), ("/moved/404", "/status/404")]
)
def test_an_answer_after_a_redirect_names_the_address_that_gave_it(
    apis: tuple[Api, Api], path: str, answered_at: str | None
):
    side, _ = apis

    answer = client(side).signed_in("GET", f"{side.address}{path}")

    assert answer.redirected_to == (None if answered_at is None else f"{side.address}{answered_at}")


def test_an_answer_that_may_pass_gives_its_status(apis: tuple[Api, Api]):
    side, _ = apis

    with pytest.raises(PassingAnswer) as raised:
        client(side).signed_in("GET", f"{side.address}/status/503")

    assert (raised.value.status, raised.value.reason) == (503, "GET 127.0.0.1 answered 503")


def test_a_redirect_followed_is_counted_as_another_call(apis: tuple[Api, Api]):
    """Adversarial round 3, L1-6: the system answers two requests, so the budget counts two."""
    side, _ = apis
    meter = CallMeter()

    client(side, meter=meter).signed_in("GET", f"{side.address}/here")

    assert meter.take() == 2


def test_a_turned_down_token_is_rejected(apis: tuple[Api, Api]):
    side, _ = apis

    with pytest.raises(TokenRejected):
        client(side).signed_in("GET", f"{side.address}/status/401")


def test_another_refusal_is_answered(apis: tuple[Api, Api]):
    side, _ = apis

    assert client(side).signed_in("GET", f"{side.address}/status/403").status == 403


def test_a_signed_in_call_that_may_change_is_a_retry(apis: tuple[Api, Api]):
    side, _ = apis

    with pytest.raises(Retry):
        client(side).signed_in("GET", f"{side.address}/status/503")


def test_a_client_not_signed_in_refuses_a_signed_in_call(apis: tuple[Api, Api]):
    side, _ = apis

    with pytest.raises(FlowCodeError) as refused:
        WebClient().signed_in("GET", f"{side.address}/ok")

    assert (refused.value.code, side.asked) == ("not-signed-in", [])


def test_a_sign_in_never_prints_its_token():
    assert TOKEN not in repr(SignIn(TOKEN, "Bearer", "https://pos.example.test"))


def test_a_task_handed_a_sign_in_has_one_with_its_access_token():
    spelled = {"scheme": "Bearer", "origin": "https://pos.example.test", "allow_http": False}

    assert sign_in_of_task(spelled, {"access_token": TOKEN}) == SignIn(TOKEN, "Bearer", "https://pos.example.test")


def test_a_task_handed_no_sign_in_has_none():
    assert sign_in_of_task(None, {"access_token": TOKEN}) is None
