"""The gate's own pieces (decision 1, design point 5).

Where a form's token is read from, and a refusal the database cannot record.
"""

import asyncio
import logging

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from starlette.responses import Response
from starlette.types import Message, Receive, Scope, Send
from upload_kit import BOUNDARY, FORM_TYPE, AFile, Arriving, form_parts

from fcon_server.app import create_app
from fcon_server.gate import (
    LARGEST_FORM,
    LONGEST_FIRST_FIELD,
    FormTooLargeError,
    Gate,
    first_field_token,
    form_token,
    read_body,
)
from fcon_server.signing import SecretKeys
from fcon_server.store.clock import SystemClock
from fcon_server.store.ids import new_id
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.transaction import Store

KEYS = SecretKeys("a-test-secret-key-of-32-characters-or-more")
NO_DATABASE = "postgresql://nobody:secret@127.0.0.1:9/nowhere"


def arriving(*chunks: bytes):
    """A `receive` giving the body in `chunks`, then a disconnect."""
    messages: list[Message] = [
        {"type": "http.request", "body": chunk, "more_body": n < len(chunks) - 1} for n, chunk in enumerate(chunks)
    ]
    messages.append({"type": "http.disconnect"})

    async def receive() -> Message:
        return messages.pop(0)

    return receive


def request(content_type: str | None = None, token_header: str | None = None) -> Scope:
    headers = [(b"content-type", content_type.encode())] if content_type else []
    if token_header is not None:
        headers.append((b"x-csrf-token", token_header.encode()))
    return {"type": "http", "method": "POST", "headers": headers}


def test_the_body_is_read_whole_from_its_chunks():
    body, _ = asyncio.run(read_body(arriving(b"csrf_", b"token=abc")))

    assert body == b"csrf_token=abc"


def test_the_body_read_is_given_to_the_app_again():
    async def read_twice() -> list[Message]:
        _, again = await read_body(arriving(b"a", b"b"))
        return [await again(), await again()]

    assert asyncio.run(read_twice()) == [
        {"type": "http.request", "body": b"ab", "more_body": False},
        {"type": "http.disconnect"},
    ]


def test_a_form_up_to_the_limit_is_read_and_one_over_it_is_not():
    whole, _ = asyncio.run(read_body(arriving(b"a" * LARGEST_FORM)))

    assert len(whole) == LARGEST_FORM
    with pytest.raises(FormTooLargeError):
        asyncio.run(read_body(arriving(b"a" * LARGEST_FORM, b"b")))


def test_the_rest_of_a_form_over_the_limit_is_not_waited_for_without_end(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("fcon_server.gate.FIRST_FIELD_WITHIN_S", 0.01)

    with pytest.raises(FormTooLargeError):
        asyncio.run(read_body(Arriving([b"a" * (LARGEST_FORM + 1)], silent=True)))


def test_the_token_is_read_from_the_forms_field():
    token, _ = asyncio.run(form_token(request("application/x-www-form-urlencoded"), arriving(b"csrf_token=abc&x=1")))

    assert token == "abc"


def test_the_header_wins_over_the_field():
    token, _ = asyncio.run(
        form_token(request("application/x-www-form-urlencoded", "from-header"), arriving(b"csrf_token=abc"))
    )

    assert token == "from-header"


def test_a_body_that_is_not_a_form_carries_no_token():
    token, _ = asyncio.run(form_token(request("application/json"), arriving(b'{"csrf_token": "abc"}')))

    assert token == ""


FILE = ("file", AFile("a.fcon", b"PK" * 10))


def token_of(arriving: Arriving, content_type: str = FORM_TYPE) -> str:
    """The token the gate reads from the start of an upload."""
    token, _ = asyncio.run(first_field_token(content_type, arriving))
    return token


def test_an_upload_s_token_is_its_first_field_whatever_chunks_it_comes_in():
    body = form_parts([("csrf_token", "abc"), FILE])

    assert token_of(Arriving([body])) == "abc"
    assert token_of(Arriving([body[at : at + 1] for at in range(len(body))])) == "abc"


def test_an_upload_is_read_no_further_than_its_token_then_given_whole():
    start, rest = form_parts([("csrf_token", "abc"), ("install", "yes")], ends=False), [b"file"] * 50
    arriving = Arriving([start, *rest])

    async def read() -> tuple[int, list[bytes]]:
        """How many messages the gate took, and every body the app then gets."""
        _, receive = await first_field_token(FORM_TYPE, arriving)
        return arriving.taken, [(await receive())["body"] for _ in range(51)]

    assert asyncio.run(read()) == (1, [start, *rest])


@pytest.mark.parametrize(
    ("content_type", "body"),
    [
        (FORM_TYPE, form_parts([FILE, ("csrf_token", "abc")])),
        ("multipart/form-data", form_parts([("csrf_token", "abc")])),
        (FORM_TYPE, b"csrf_token=abc"),
        (FORM_TYPE, b"before\r\n" + form_parts([("csrf_token", "abc")])),
        (FORM_TYPE, f"--{BOUNDARY}\r\n\r\nabc\r\n--{BOUNDARY}--".encode()),
        (FORM_TYPE, form_parts([("csrf_token", "a" * LONGEST_FIRST_FIELD)])),
    ],
    ids=["after-the-file", "no-boundary", "no-form", "text-before-it", "no-name", "too-long"],
)
def test_an_upload_whose_first_field_is_no_token_has_none(content_type: str, body: bytes):
    assert token_of(Arriving([body]), content_type) == ""


def test_a_first_field_that_never_ends_is_read_no_further_than_its_limit():
    arriving = Arriving([form_parts([("csrf_token", "a")], ends=False)[:-2], *[b"a" * 1000] * 500])

    assert (token_of(arriving), arriving.taken < 70) == ("", True)


def test_a_first_field_that_stops_arriving_is_not_waited_for_without_end(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("fcon_server.gate.FIRST_FIELD_WITHIN_S", 0.01)

    assert token_of(Arriving([b"--"], silent=True)) == ""


def test_a_visitor_gone_while_the_token_is_read_leaves_no_token():
    assert token_of(Arriving([b"--"], cut_off=True)) == ""


def test_a_refusal_the_database_cannot_record_still_gets_the_expired_page(caplog: pytest.LogCaptureFixture):
    client = TestClient(create_app(NO_DATABASE, keys=KEYS))

    response = client.post("/sign-out", headers={"Origin": "https://elsewhere.example"})

    h1 = BeautifulSoup(response.text, "html.parser").h1
    assert (response.status_code, h1.get_text(strip=True) if h1 else "") == (403, "This form has expired")
    assert [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING] == [
        "a refused form could not be audited: the database did not answer"
    ]


def test_a_websocket_is_closed_before_any_route():
    """No websocket route is open by default: the gate closes every one."""
    reached: list[Scope] = []

    async def route(scope: Scope, receive: Receive, send: Send) -> None:
        reached.append(scope)

    gate = Gate(
        route,  # pyright: ignore[reportArgumentType] - any ASGI app does
        store=Store(OneConnectionEach(NO_DATABASE, "test"), SystemClock(), new_id),
        clock=SystemClock(),
        new_id=new_id,
        open_paths=frozenset({"/live"}),
        open_prefixes=(),
        sign_in_path="/sign-in",
        error_page=Response,
        form_expired_page=Response,
        form_too_large_page=Response,
        choose_password_path="/choose-password",
        while_choosing=frozenset(),
    )
    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    asyncio.run(gate({"type": "websocket", "path": "/live", "headers": []}, arriving(), send))

    assert (reached, sent) == ([], [{"type": "websocket.close", "code": 1008, "reason": ""}])
