"""The worker's OAuth2 client against a stub token address (spec: oauth2-sign-in; oauth2-tokens design decision 3).

The stub is a local HTTP server on a thread of its own: each test sets the answer it gives and
reads back the requests it was sent. The client posts the grant as a form, tells a passing
failure from a refusal, keeps only a recognised OAuth2 code, and never keeps the system's words.
"""

import base64
import socket
import ssl
import threading
from collections.abc import Iterator
from typing import Self

import pytest
from token_address_kit import TokenAddress

from fcon_sdk.kit import OAuth2
from fcon_server.connections import oauth2
from fcon_server.connections.oauth2 import Issued, Passing, Refused, SignInValues, failure_words, get_token

CLIENT_SECRET = "cl13nt-s3cr3t"
REFRESH_TOKEN = "r3fr3sh-t0k3n"
ACCESS_TOKEN = "acc3ss-t0k3n"


def declared(grant: str = "refresh_token", client_auth: str = "basic") -> OAuth2:
    return OAuth2(
        grant=grant,  # pyright: ignore[reportArgumentType] - one of the grants
        token_url="token_url",
        client_id="client_id",
        client_secret="client_secret",
        refresh_token="refresh_token",
        base_url="base_url",
        client_auth=client_auth,  # pyright: ignore[reportArgumentType] - one of the ways
    )


def values(url: str, scope: str | None = None) -> SignInValues:
    return SignInValues(url, "shop client", CLIENT_SECRET, REFRESH_TOKEN, scope)


def sign_in(url: str, *, grant: str = "refresh_token", client_auth: str = "basic", scope: str | None = None):
    return get_token(declared(grant, client_auth), values(url, scope), allow_http=True)


A_TOKEN = {"access_token": ACCESS_TOKEN, "token_type": "Bearer", "expires_in": 3600}


def test_a_token_the_system_gives_is_issued_with_its_lifetime(token_address: TokenAddress):
    token_address.answers(body=A_TOKEN)

    issued = sign_in(token_address.url)

    assert isinstance(issued, Issued)
    assert (issued.access_token, issued.expires_in, issued.refresh_token) == (ACCESS_TOKEN, 3600, None)


def test_a_new_refresh_token_given_with_the_token_comes_with_it(token_address: TokenAddress):
    token_address.answers(body=A_TOKEN | {"refresh_token": "n3w-r3fr3sh"})

    assert sign_in(token_address.url) == Issued(ACCESS_TOKEN, 3600, "n3w-r3fr3sh")


def test_an_empty_new_refresh_token_is_none(token_address: TokenAddress):
    """Codex review: an empty refresh token never takes the place of the one the side holds."""
    token_address.answers(body=A_TOKEN | {"refresh_token": ""})

    assert sign_in(token_address.url) == Issued(ACCESS_TOKEN, 3600, None)


def test_a_lifetime_given_as_text_is_read_as_seconds(token_address: TokenAddress):
    token_address.answers(body=A_TOKEN | {"expires_in": "3599"})

    assert sign_in(token_address.url) == Issued(ACCESS_TOKEN, 3599, None)


def test_a_refresh_token_grant_posts_the_refresh_token_as_a_form(token_address: TokenAddress):
    token_address.answers(body=A_TOKEN)

    sign_in(token_address.url)

    assert token_address.received[0].form == {"grant_type": ["refresh_token"], "refresh_token": [REFRESH_TOKEN]}
    assert token_address.received[0].headers["content-type"] == "application/x-www-form-urlencoded"


def test_a_client_credentials_grant_posts_no_refresh_token(token_address: TokenAddress):
    token_address.answers(body=A_TOKEN)

    sign_in(token_address.url, grant="client_credentials")

    assert token_address.received[0].form == {"grant_type": ["client_credentials"]}


def test_the_scope_is_posted_when_given(token_address: TokenAddress):
    token_address.answers(body=A_TOKEN)

    sign_in(token_address.url, scope="ZohoInventory.items.READ")

    assert token_address.received[0].form["scope"] == ["ZohoInventory.items.READ"]


def test_the_client_signs_in_with_a_basic_header_by_default(token_address: TokenAddress):
    token_address.answers(body=A_TOKEN)

    sign_in(token_address.url)

    spelled = base64.b64encode(f"shop+client:{CLIENT_SECRET}".encode()).decode()
    assert token_address.received[0].headers["authorization"] == f"Basic {spelled}"
    assert "client_secret" not in token_address.received[0].form


def test_the_client_may_sign_in_with_its_details_in_the_form(token_address: TokenAddress):
    token_address.answers(body=A_TOKEN)

    sign_in(token_address.url, client_auth="body")

    received = token_address.received[0]
    assert (received.form["client_id"], received.form["client_secret"]) == (["shop client"], [CLIENT_SECRET])
    assert "authorization" not in received.headers


@pytest.mark.parametrize("lifetime", [300, 60])
def test_a_token_lasting_5_minutes_or_less_is_refused(token_address: TokenAddress, lifetime: int):
    token_address.answers(body=A_TOKEN | {"expires_in": lifetime})

    assert sign_in(token_address.url) == Refused("short_lived")


def test_a_lifetime_over_a_year_is_kept_as_a_year(token_address: TokenAddress):
    token_address.answers(body=A_TOKEN | {"expires_in": 10**20})

    assert sign_in(token_address.url) == Issued(ACCESS_TOKEN, 365 * 24 * 3600, None)


def test_a_short_lived_tokens_new_refresh_token_is_still_kept(token_address: TokenAddress):
    token_address.answers(body=A_TOKEN | {"expires_in": 300, "refresh_token": "n3w-r3fr3sh"})

    assert sign_in(token_address.url) == Refused("short_lived", refresh_token="n3w-r3fr3sh")


@pytest.mark.parametrize(
    "answer",
    [
        {"token_type": "Bearer", "expires_in": 3600},
        {"access_token": ACCESS_TOKEN},
        {"access_token": ACCESS_TOKEN, "expires_in": "an hour"},
        {"access_token": ACCESS_TOKEN, "expires_in": "3600²"},
        {"access_token": ACCESS_TOKEN, "expires_in": True},
        {"access_token": 7, "expires_in": 3600},
        {"access_token": "", "expires_in": 3600},
        {"access_token": ACCESS_TOKEN, "expires_in": 3600, "refresh_token": 7},
        ["not", "an", "object"],
    ],
    ids=[
        "no-token",
        "no-lifetime",
        "lifetime-in-words",
        "lifetime-with-a-digit-not-ascii",
        "lifetime-a-boolean",
        "token-not-text",
        "token-empty",
        "refresh-not-text",
        "a-list",
    ],
)
def test_an_answer_without_a_token_and_its_lifetime_is_refused(token_address: TokenAddress, answer: object):
    token_address.answers(body=answer)

    assert sign_in(token_address.url) == Refused("refused")


def test_an_answer_that_is_not_json_is_refused(token_address: TokenAddress):
    token_address.answers(body=b"<html>signed in</html>")

    assert sign_in(token_address.url) == Refused("refused")


def test_an_answer_larger_than_64_kib_is_refused_unread(token_address: TokenAddress):
    token_address.answers(body=A_TOKEN | {"padding": "x" * 70_000})

    assert sign_in(token_address.url) == Refused("refused")


@pytest.mark.parametrize("code", sorted(oauth2.KNOWN_CODES))
@pytest.mark.parametrize("status", [400, 401])
def test_a_refusal_keeps_a_code_the_hub_recognises(token_address: TokenAddress, status: int, code: str):
    token_address.answers(status, {"error": code})

    assert sign_in(token_address.url) == Refused(code)  # pyright: ignore[reportArgumentType] - a known code


@pytest.mark.parametrize(
    "body",
    [
        {"error": "invalid_code"},
        {"error": 7},
        {"error": ["invalid_client"]},
        {"message": "no"},
        b"bad request",
        b"{" + b" " * 70_000 + b"}",
    ],
    ids=["unknown-code", "code-a-number", "code-a-list", "no-code", "not-json", "too-large"],
)
def test_a_refusal_without_a_code_the_hub_recognises_is_the_system_refusing(token_address: TokenAddress, body: object):
    token_address.answers(400, body)

    assert sign_in(token_address.url) == Refused("refused")


def test_a_refusal_keeps_none_of_the_systems_words(token_address: TokenAddress):
    token_address.answers(400, {"error": "invalid_client", "error_description": f"bad secret {CLIENT_SECRET}"})

    refused = sign_in(token_address.url)

    assert CLIENT_SECRET not in repr(refused)
    assert refused == Refused("invalid_client")


@pytest.mark.parametrize("status", [403, 404])
def test_another_client_error_is_the_system_refusing(token_address: TokenAddress, status: int):
    token_address.answers(status, {"error": "invalid_client"})

    assert sign_in(token_address.url) == Refused("refused")


@pytest.mark.parametrize("status", [408, 429, 500, 503])
def test_an_answer_that_may_change_on_its_own_is_passing(token_address: TokenAddress, status: int):
    token_address.answers(status, {})

    assert sign_in(token_address.url) == Passing(None)


def test_a_passing_answer_keeps_the_wait_the_system_asks_for(token_address: TokenAddress):
    token_address.answers(429, {}, **{"Retry-After": "30"})

    passing = sign_in(token_address.url)

    assert isinstance(passing, Passing)
    assert passing.retry_after_s == 30


def test_a_wait_over_an_hour_is_kept_as_an_hour(token_address: TokenAddress):
    token_address.answers(429, {}, **{"Retry-After": "99999999999999999999"})

    assert sign_in(token_address.url) == Passing(3600)


def test_a_wait_with_a_digit_not_ascii_is_not_kept(token_address: TokenAddress):
    token_address.answers(429, {}, **{"Retry-After": "3²"})

    assert sign_in(token_address.url) == Passing(None)


class _BrokenAnswer:
    """An answer whose connection fails as its body is read, as a TLS error would."""

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def read1(self, _size: int = -1, /) -> bytes:
        raise ssl.SSLError("record layer failure")


class _BrokenOpener:
    """An opener whose every call's body fails as it is read."""

    def open(self, *_args: object, **_kwargs: object) -> _BrokenAnswer:
        return _BrokenAnswer()


def test_a_connection_failing_as_the_answer_is_read_is_passing(
    token_address: TokenAddress, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(oauth2, "_OPENER", _BrokenOpener())

    assert sign_in(token_address.url) == Passing(None)


def test_a_wait_given_as_a_date_is_not_kept(token_address: TokenAddress):
    token_address.answers(503, {}, **{"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"})

    assert sign_in(token_address.url) == Passing(None)


def test_a_redirect_is_refused_as_the_wrong_address(token_address: TokenAddress):
    token_address.answers(302, {}, Location="https://elsewhere.example.test/token")

    assert sign_in(token_address.url) == Refused("address")
    assert len(token_address.received) == 1


def test_a_token_address_that_cannot_be_reached_is_passing(free_port: int):
    assert sign_in(f"http://127.0.0.1:{free_port}/oauth/token") == Passing(None)


@pytest.fixture
def garbled_port() -> Iterator[int]:
    """A port on 127.0.0.1 that answers one connection with a line that is not HTTP, then hangs up."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()

        def garble() -> None:
            accepted, _ = listener.accept()
            with accepted:
                accepted.recv(65536)
                accepted.sendall(b"NOT HTTP AT ALL\r\n\r\n")

        thread = threading.Thread(target=garble, daemon=True)
        thread.start()
        yield listener.getsockname()[1]
        thread.join(timeout=5)


def test_a_token_address_that_does_not_speak_http_is_passing(garbled_port: int):
    assert sign_in(f"http://127.0.0.1:{garbled_port}/oauth/token") == Passing(None)


def test_a_token_address_that_never_answers_is_passing(silent_port: int, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(oauth2, "TIMEOUT_S", 0.2)

    assert sign_in(f"http://127.0.0.1:{silent_port}/oauth/token") == Passing(None)


@pytest.fixture
def dripping_port() -> Iterator[int]:
    """A port on 127.0.0.1 that answers one connection 200, then sends its body a byte at a time, each well within the timeout."""
    stopped = threading.Event()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()

        def drip() -> None:
            accepted, _ = listener.accept()
            with accepted:
                accepted.recv(65536)
                accepted.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n")
                while not stopped.wait(0.02):
                    try:
                        accepted.sendall(b" ")
                    except OSError:  # the client gave up and hung up
                        return

        thread = threading.Thread(target=drip, daemon=True)
        thread.start()
        yield listener.getsockname()[1]
        stopped.set()
        thread.join(timeout=5)


def test_a_token_address_answering_past_the_calls_deadline_is_passing(
    dripping_port: int, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(oauth2, "DEADLINE_S", 0.3)

    assert sign_in(f"http://127.0.0.1:{dripping_port}/oauth/token") == Passing(None)


def test_a_plain_http_token_address_is_refused_unless_allowed(token_address: TokenAddress):
    refused = get_token(declared(), values(token_address.url), allow_http=False)

    assert (refused, token_address.received) == (Refused("address"), [])


@pytest.mark.parametrize(
    "url", ["file:///etc/passwd", "ftp://pos.example.test/token", "https:///token"], ids=["file", "ftp", "no-host"]
)
def test_a_token_address_that_is_not_a_web_address_is_refused(url: str):
    assert get_token(declared(), values(url), allow_http=True) == Refused("address")


def test_a_refresh_token_grant_without_a_refresh_token_is_a_mistake_of_the_caller(token_address: TokenAddress):
    with pytest.raises(ValueError, match="needs the refresh token"):
        get_token(declared(), SignInValues(token_address.url, "shop", CLIENT_SECRET), allow_http=True)


def test_an_issued_token_never_prints_its_values():
    shown = repr(Issued(ACCESS_TOKEN, 3600, REFRESH_TOKEN)) + repr(Refused("short_lived", refresh_token=REFRESH_TOKEN))

    assert ACCESS_TOKEN not in shown
    assert REFRESH_TOKEN not in shown


def test_the_values_signed_in_with_never_print_their_secrets():
    shown = repr(values("https://pos.example.test/oauth/token"))

    assert CLIENT_SECRET not in shown
    assert REFRESH_TOKEN not in shown


@pytest.mark.parametrize(
    ("code", "words"),
    [
        ("invalid_client", "the client is not accepted"),
        ("refused", "the system refused the sign-in"),
        ("short_lived", "the system's tokens last 5 minutes or less, which isn't supported"),
        ("address", "the token address must use https and answer without redirecting"),
        ("not_set", "the sign-in's settings and secrets aren't all set"),
        (
            "other_address",
            "the sign-in's secrets were not saved for its token and base addresses, so they must be set again",
        ),
    ],
)
def test_a_failure_is_said_in_the_hubs_own_words(code: str, words: str):
    assert failure_words(code) == words  # pyright: ignore[reportArgumentType] - a failure code


def test_every_failure_has_words_of_its_own():
    said = [failure_words(code) for code in oauth2.FAILURES]

    assert len(set(said)) == len(oauth2.FAILURES)
