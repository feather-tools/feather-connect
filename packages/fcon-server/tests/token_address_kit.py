"""A stub token address for the server's tests: a local HTTP server on a thread of its own (oauth2-tokens design decision 11).

Each test sets the answer it gives (`TokenAddress.answers`) and reads back the requests it was
sent (`received`); `before_answer`, when set, runs as a request comes, before the answer, as if
something else changed meanwhile. The fixtures `token_server` and `token_address` are the
server tests' own (`conftest.py`).
"""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import cast
from urllib.parse import parse_qs


@dataclass
class Received:
    """One request the stub token address was sent: its headers (names in lower case) and its form."""

    headers: dict[str, str]
    form: dict[str, list[str]]


@dataclass
class StubAnswer:
    """What the stub answers: a status, headers, a body."""

    status: int = 200
    headers: dict[str, str] = field(default_factory=dict[str, str])
    body: bytes = b""


class TokenServer(ThreadingHTTPServer):
    """A local token address: it answers `answer` and keeps what it was sent in `received`, running `before_answer` first."""

    answer: StubAnswer
    received: list[Received]
    before_answer: Callable[[], None] | None = None

    def reset(self) -> None:
        """Answers a plain 200 again, with nothing received and nothing run before."""
        self.answer, self.received, self.before_answer = StubAnswer(), [], None


class TokenHandler(BaseHTTPRequestHandler):
    """Answers every POST with the server's answer, keeping the request."""

    def do_POST(self) -> None:  # noqa: V105  # http.server calls it
        length = int(self.headers.get("Content-Length", "0"))
        form = parse_qs(self.rfile.read(length).decode())
        server = cast(TokenServer, self.server)
        server.received.append(Received({k.lower(): v for k, v in self.headers.items()}, form))
        if server.before_answer is not None:
            server.before_answer()
        answer = server.answer
        self.send_response(answer.status)
        for name, value in answer.headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(answer.body)))
        self.end_headers()
        self.wfile.write(answer.body)

    def log_message(self, format: str, *args: object) -> None:  # the base class's name
        """Keeps the test's output quiet."""


@dataclass
class TokenAddress:
    """The stub token address a test signs in at."""

    server: TokenServer

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/oauth/token"

    @property
    def received(self) -> list[Received]:
        return self.server.received

    def answers(self, status: int = 200, body: object = None, **headers: str) -> None:
        """Sets the answer: `body` as JSON, unless it is bytes already."""
        spelled = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.server.answer = StubAnswer(status, {"Content-Type": "application/json", **headers}, spelled)
