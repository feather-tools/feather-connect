"""Signed-in calls of a side whose operator chose how it signs in (spec: sign-in-choice; http-connector design decision 2).

A call carries the side's key in its header, or its user and password in a Basic form, or
nothing, and goes only to the side's base address's origin, whichever way was chosen; only a side
with no sign-in may use plain http. What can't be sent stops the call before it is made, a 401
says what to check, and an answer has a size limit. The tests call two local web APIs: the
side's, and another one that must never be sent anything.
"""

import threading
from base64 import b64encode
from collections.abc import Iterator
from dataclasses import replace
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import cast

import pytest

from fcon_sdk.boundary import web
from fcon_sdk.boundary.frames import ProtocolError
from fcon_sdk.boundary.signing_in import (
    KeySignIn,
    OpenSide,
    PasswordSignIn,
    SignInFail,
    hidden_values,
    sign_in_of_task,
)
from fcon_sdk.boundary.web import WebClient
from fcon_sdk.changes import Fail, Retry

KEY, PASSWORD = "k3y-0f-the-shop", "p4ss:w0rd"
BASIC = b64encode(f"José:{PASSWORD}".encode()).decode()


class _Api(ThreadingHTTPServer):
    """A local web API: it keeps each request's path and headers, and answers as the path says."""

    asked: list[tuple[str, Message]]
    elsewhere: str = ""

    @property
    def address(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"


class _Answers(BaseHTTPRequestHandler):
    """`/ok` answers 200, `/status/<n>` that status, `/away` redirects to the other API, `/cut` ends its body early.

    `/unsized` answers without saying how long its body is.
    """

    def do_GET(self) -> None:  # noqa: V105  # http.server calls it
        server = cast(_Api, self.server)
        server.asked.append((self.path, self.headers))
        if self.path == "/away":
            self.send_response(302)
            self.send_header("Location", f"{server.elsewhere}/ok")
            self.end_headers()
            return
        self.send_response(int(self.path.rsplit("/", 1)[1]) if self.path.startswith("/status/") else 200)
        if self.path != "/unsized":
            self.send_header("Content-Length", "9" if self.path == "/cut" else "6")
        self.end_headers()
        self.wfile.write(b"answer")

    def log_message(self, format: str, *args: object) -> None:  # the base class's name
        """Keeps the test's output quiet."""


def _serve() -> _Api:
    server = _Api(("127.0.0.1", 0), _Answers)
    server.asked = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture(scope="module")
def servers() -> Iterator[tuple[_Api, _Api]]:
    side, other = _serve(), _serve()
    side.elsewhere = other.address
    yield side, other
    for server in (side, other):
        server.shutdown()
        server.server_close()


@pytest.fixture
def api(servers: tuple[_Api, _Api]) -> _Api:
    """The side's web API, asked nothing yet, as the other one is."""
    for server in servers:
        server.asked.clear()
    return servers[0]


def by_key(api: _Api) -> KeySignIn:
    return KeySignIn(
        secret=KEY, header="X-Api-Key", side="read", connection="shop-api", origin=api.address, allow_http=True
    )


def by_password(api: _Api) -> PasswordSignIn:
    return PasswordSignIn(
        secret=PASSWORD, user="José", side="write", connection="shop-api", origin=api.address, allow_http=True
    )


def failure(sign_in: KeySignIn | PasswordSignIn | OpenSide, url: str) -> str:
    with pytest.raises(Fail) as failed:
        WebClient(sign_in).signed_in("GET", url)
    return failed.value.reason


def test_a_key_is_sent_in_its_header(api: _Api):
    WebClient(by_key(api)).signed_in("GET", f"{api.address}/ok")

    ((_, headers),) = api.asked
    assert (headers.get_all("X-Api-Key"), headers["Authorization"]) == ([KEY], None)


def test_the_sides_key_replaces_one_the_package_gives(api: _Api):
    WebClient(by_key(api)).signed_in("GET", f"{api.address}/ok", headers={"x-api-key": "another"})

    ((_, headers),) = api.asked
    assert headers.get_all("X-Api-Key") == [KEY]


def test_a_user_and_password_are_sent_in_the_basic_form(api: _Api):
    WebClient(by_password(api)).signed_in("GET", f"{api.address}/ok")

    ((_, headers),) = api.asked
    assert headers.get_all("Authorization") == [f"Basic {BASIC}"]


def test_a_side_with_no_sign_in_sends_nothing_of_one(api: _Api):
    answer = WebClient(OpenSide(origin=api.address)).signed_in("GET", f"{api.address}/ok")

    ((_, headers),) = api.asked
    assert (answer.status, headers["Authorization"]) == (200, None)


@pytest.mark.parametrize("path", ["direct", "redirect"])
@pytest.mark.parametrize("way", ["key", "password", "open"])
def test_no_way_calls_another_address(servers: tuple[_Api, _Api], api: _Api, way: str, path: str):
    other = servers[1]
    sign_in = {"key": by_key(api), "password": by_password(api), "open": OpenSide(origin=api.address)}[way]

    said = failure(sign_in, f"{other.address}/ok" if path == "direct" else f"{api.address}/away")

    assert said == f"a signed-in call may go only to the side's base address, not {other.address}"
    assert other.asked == []


@pytest.mark.parametrize("way", ["key", "password"])
def test_a_side_that_signs_in_makes_no_call_over_plain_http(api: _Api, way: str):
    sign_in = replace({"key": by_key(api), "password": by_password(api)}[way], allow_http=False)

    assert (failure(sign_in, f"{api.address}/ok"), api.asked) == ("a signed-in call must use https", [])


@pytest.mark.parametrize(
    ("way", "said"),
    [
        ("key", "shop-api's system refused the API key of the read side: check the connection's sign-in"),
        (
            "password",
            "shop-api's system refused the user and password of the write side: check the connection's sign-in",
        ),
    ],
)
def test_a_refused_sign_in_says_which_to_check(api: _Api, way: str, said: str):
    sign_in = {"key": by_key(api), "password": by_password(api)}[way]

    assert failure(sign_in, f"{api.address}/status/401") == said


def test_a_401_to_a_side_with_no_sign_in_is_answered(api: _Api):
    answer = WebClient(OpenSide(origin=api.address)).signed_in("GET", f"{api.address}/status/401")

    assert answer.status == 401


@pytest.mark.parametrize(
    ("changes", "said"),
    [
        ({"secret": ""}, "the API key of the read side of shop-api isn't set"),
        (
            {"secret": "k3y\r\nX-Admin: yes"},
            "the API key of the read side of shop-api holds a character no header can carry",
        ),
        ({"secret": "k3y "}, "the API key of the read side of shop-api holds a character no header can carry"),
        ({"secret": "schlüssel"}, "the API key of the read side of shop-api holds a character no header can carry"),
        ({"header": "X-Key\r\nX-Admin"}, "the header of the read side of shop-api can't carry an API key"),
        ({"header": "Host"}, "the header of the read side of shop-api can't carry an API key"),
    ],
    ids=["not-set", "line-break", "ends-in-a-space", "not-ascii", "header-line-break", "calls-own-header"],
)
def test_a_key_that_cannot_be_sent_stops_the_call(api: _Api, changes: dict[str, str], said: str):
    assert (failure(replace(by_key(api), **changes), f"{api.address}/ok"), api.asked) == (said, [])  # pyright: ignore[reportArgumentType] - texts only


@pytest.mark.parametrize(
    ("changes", "said"),
    [
        ({"secret": ""}, "the password of the write side of shop-api isn't set"),
        ({"user": ""}, "the user of the write side of shop-api isn't set"),
        ({"user": "shop:x"}, "the user of the write side of shop-api can't have a colon or a line break"),
        ({"user": "shop\r\nx"}, "the user of the write side of shop-api can't have a colon or a line break"),
    ],
    ids=["no-password", "no-user", "colon", "line-break"],
)
def test_a_user_and_password_that_cannot_be_sent_stop_the_call(api: _Api, changes: dict[str, str], said: str):
    assert (failure(replace(by_password(api), **changes), f"{api.address}/ok"), api.asked) == (said, [])  # pyright: ignore[reportArgumentType] - texts only


@pytest.mark.parametrize("path", ["/ok", "/unsized", "/status/404"])
def test_an_answer_over_the_limit_fails_the_call(api: _Api, monkeypatch: pytest.MonkeyPatch, path: str):
    monkeypatch.setattr(web, "LONGEST_ANSWER", 5)

    assert failure(by_key(api), f"{api.address}{path}") == "GET 127.0.0.1 answered with more than 5 bytes"


@pytest.mark.parametrize("path", ["/ok", "/unsized"])
def test_an_answer_at_the_limit_is_given_whole(api: _Api, monkeypatch: pytest.MonkeyPatch, path: str):
    monkeypatch.setattr(web, "LONGEST_ANSWER", 6)

    assert WebClient(by_key(api)).signed_in("GET", f"{api.address}{path}").body == b"answer"


def test_an_answer_cut_short_is_tried_again(api: _Api):
    with pytest.raises(Retry, match=r"^GET 127\.0\.0\.1 gave no whole answer: IncompleteRead$"):
        WebClient(by_key(api)).signed_in("GET", f"{api.address}/cut")


def test_a_sign_in_never_prints_its_secret(api: _Api):
    assert (KEY in repr(by_key(api)), PASSWORD in repr(by_password(api))) == (False, False)


def test_a_task_handed_a_key_has_it_with_its_header(api: _Api):
    spelled = {
        "kind": "api_key",
        "header": "X-Api-Key",
        "side": "read",
        "connection": "shop-api",
        "origin": api.address,
        "allow_http": True,
    }

    assert sign_in_of_task(spelled, {"sign_in_secret": KEY}) == by_key(api)


def test_a_task_handed_a_password_has_it_with_its_user(api: _Api):
    spelled = {
        "kind": "password",
        "user": "José",
        "side": "write",
        "connection": "shop-api",
        "origin": api.address,
        "allow_http": True,
    }

    assert sign_in_of_task(spelled, {"sign_in_secret": PASSWORD}) == by_password(api)


def test_a_task_of_a_side_with_no_sign_in_has_its_address(api: _Api):
    assert sign_in_of_task({"kind": "none", "origin": api.address}, {}) == OpenSide(origin=api.address)


def test_a_task_handed_an_unknown_kind_is_refused():
    with pytest.raises(ProtocolError, match="magic"):
        sign_in_of_task({"kind": "magic", "origin": "https://shop.example.test"}, {})


def test_a_refused_sign_in_is_told_apart_from_the_packages_own_failures(api: _Api):
    with pytest.raises(SignInFail):
        WebClient(by_key(api)).signed_in("GET", f"{api.address}/status/401")


def test_the_password_is_hidden_as_typed_and_as_sent():
    spelled = {"kind": "password", "user": "José", "side": "read", "connection": "c", "origin": "https://a.test"}

    assert hidden_values(spelled, {"sign_in_secret": PASSWORD, "other": "0ther"}) == [
        PASSWORD,
        "0ther",
        BASIC.rstrip("="),
    ]


def test_a_task_with_no_password_hides_its_secrets_as_they_are():
    assert hidden_values({"kind": "none", "origin": "https://a.test"}, {"other": "0ther"}) == ["0ther"]


@pytest.mark.parametrize(
    ("typed", "hidden"),
    [
        ("Bearer sh0p-t0k3n", ["Bearer sh0p-t0k3n", "sh0p-t0k3n"]),
        ("ApiKey  id=7 sh0p-t0k3n", ["ApiKey  id=7 sh0p-t0k3n", "id=7 sh0p-t0k3n"]),
        ("k3y-0f-the-sh0p", ["k3y-0f-the-sh0p"]),
    ],
    ids=["a-word-before-it", "two-spaces", "the-key-alone"],
)
def test_a_key_typed_after_a_word_is_hidden_without_the_word_too(typed: str, hidden: list[str]):
    spelled = {
        "kind": "api_key",
        "header": "Authorization",
        "side": "read",
        "connection": "c",
        "origin": "https://a.test",
    }

    assert hidden_values(spelled, {"sign_in_secret": typed}) == hidden
