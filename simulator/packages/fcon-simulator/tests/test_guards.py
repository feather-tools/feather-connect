"""Tests of the body cap's edge (fcon_simulator.guards, design decision 7, Threats).

The app's own routes all read the body before they answer (test_api.py drives them); these run
the cap around a bare ASGI app, for an answer begun before the body went past the cap.
"""

import asyncio

import pytest
from starlette.types import Message, Receive, Scope, Send

from fcon_simulator.guards import BodyLimit, BodyTooLargeError

SCOPE: Scope = {"type": "http", "method": "POST", "path": "/", "headers": []}


async def answers_then_reads(scope: Scope, receive: Receive, send: Send) -> None:
    """An app that starts its answer, then reads the body to its end."""
    await send({"type": "http.response.start", "status": 200, "headers": []})
    while (await receive()).get("more_body", False):
        pass


def test_an_answer_begun_before_the_body_passed_the_cap_is_cut_short() -> None:
    chunks = iter([b"12345", b"67890"])
    sent: list[Message] = []

    async def receive() -> Message:
        body = next(chunks, b"")
        return {"type": "http.request", "body": body, "more_body": bool(body)}

    async def send(message: Message) -> None:
        sent.append(message)

    asyncio.run(BodyLimit(answers_then_reads, limit=8)(SCOPE, receive, send))

    assert sent == [{"type": "http.response.start", "status": 200, "headers": []}]


@pytest.mark.parametrize("declared", ["", "ten"])
def test_a_content_length_that_is_no_number_is_left_to_the_server(declared: str) -> None:
    sent: list[Message] = []

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Message) -> None:
        sent.append(message)

    scope = {**SCOPE, "headers": [(b"content-length", declared.encode())]}
    asyncio.run(BodyLimit(answers_then_reads, limit=8)(scope, receive, send))

    assert sent[0]["status"] == 200


async def reads_again_after_the_cap(scope: Scope, receive: Receive, send: Send) -> None:
    """An app that catches the first refusal of its read and reads once more."""
    try:
        while (await receive()).get("more_body", False):
            pass
    except BodyTooLargeError:
        await receive()


def test_a_read_after_the_body_passed_the_cap_is_refused_too() -> None:
    chunks = iter([b"12345", b"67890"])
    sent: list[Message] = []

    async def receive() -> Message:
        body = next(chunks, b"")
        return {"type": "http.request", "body": body, "more_body": bool(body)}

    async def send(message: Message) -> None:
        sent.append(message)

    asyncio.run(BodyLimit(reads_again_after_the_cap, limit=8)(SCOPE, receive, send))

    assert sent[0]["status"] == 413
