"""How the command line calls a server's API (server-commands, design decisions 2 and 4; package-registry, decision 3).

With the standard library, the token as `Authorization: Bearer`, following no redirect, and
waiting a limited time. Every way the call can fail is a finding a person can act on (exit code 2),
never a traceback. A file is put as the body, read from disk as it is sent, and a refusal the
server answers before reading it is still said. A small in-process server stands in for the
server here; the commands' own tests call the real one.
"""

import json
import socket
import struct
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast

import pytest

from fcon_cli.api_client import call, put_file
from fcon_cli.environments import Environment
from fcon_cli.project.findings import UsedWronglyError

TOKEN = "fcon_" + "t" * 43


class FakeServer(ThreadingHTTPServer):
    """A server answering every GET with `status`, `headers` and `body`, recording what it was sent."""

    status = 200
    headers: tuple[tuple[str, str], ...] = (("Content-Type", "application/json"),)
    body = b"{}"
    raw: bytes | None = None  # when set, the whole answer, status line and all, as it is sent
    then: str = "close"  # after `raw`: "close", "reset" (the connection broken off) or "hold" (silent)

    reads_body = True  # a PUT's body is read before the answer; False answers without reading it

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Answer)
        self.paths: list[str] = []
        self.authorization: list[str | None] = []
        self.released = threading.Event()  # ends a "hold"
        self.put: list[tuple[dict[str, str], bytes]] = []  # each PUT's headers and the body read


class Answer(BaseHTTPRequestHandler):
    """Answers as its server says, after recording the request."""

    def do_GET(self) -> None:
        fake = cast(FakeServer, self.server)
        fake.paths.append(self.path)
        fake.authorization.append(self.headers.get("Authorization"))
        self.answer(fake)

    def do_PUT(self) -> None:
        fake = cast(FakeServer, self.server)
        fake.paths.append(self.path)
        length = int(self.headers.get("Content-Length", "0"))
        fake.put.append((dict(self.headers.items()), self.rfile.read(length) if fake.reads_body else b""))
        self.answer(fake)

    def answer(self, fake: FakeServer) -> None:
        if fake.raw is not None:
            self.wfile.write(fake.raw)
            self.wfile.flush()
            if fake.then == "reset":
                self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                self.connection.close()
            elif fake.then == "hold":
                fake.released.wait()
            return
        self.send_response(fake.status)
        for name, value in fake.headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(fake.body)

    def log_message(self, format: str, *args: object) -> None:
        """Says nothing: the tests read what was recorded."""


def running() -> Iterator[FakeServer]:
    server = FakeServer()
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    yield server
    server.released.set()
    server.shutdown()
    server.server_close()


@pytest.fixture
def fake() -> Iterator[FakeServer]:
    yield from running()


@pytest.fixture
def proxy() -> Iterator[FakeServer]:
    """A server standing in for a proxy the user's settings name."""
    yield from running()


def at(port: int) -> Environment:
    return Environment("staging", f"http://127.0.0.1:{port}", TOKEN)


def refused(environment: Environment, timeout_s: float = 5) -> tuple[str, str, str]:
    with pytest.raises(UsedWronglyError) as raised:
        call(environment, "GET", "/api/v1/status", timeout_s=timeout_s)
    finding = raised.value.finding
    return finding.code, finding.message, finding.fix


def test_the_answer_is_the_json_object_the_server_sent(fake: FakeServer):
    fake.body = b'{"environment": "staging"}'

    assert call(at(fake.server_port), "GET", "/api/v1/status") == {"environment": "staging"}


def test_the_token_is_sent_as_a_bearer_token(fake: FakeServer):
    call(at(fake.server_port), "GET", "/api/v1/status")

    assert fake.authorization == [f"Bearer {TOKEN}"]


def test_the_path_is_asked_of_the_environments_address(fake: FakeServer):
    environment = Environment("staging", f"http://127.0.0.1:{fake.server_port}/", TOKEN)

    call(environment, "GET", "/api/v1/runs?limit=5")

    assert fake.paths == ["/api/v1/runs?limit=5"]


def test_a_redirect_is_never_followed(fake: FakeServer):
    fake.status, fake.headers = 302, (("Location", f"http://127.0.0.1:{fake.server_port}/elsewhere"),)

    assert (refused(at(fake.server_port))[0], fake.paths) == ("redirect-refused", ["/api/v1/status"])


def test_a_token_refused_says_it_is_not_valid_for_the_environment(fake: FakeServer):
    fake.status = 401

    assert refused(at(fake.server_port))[:2] == ("token-not-valid", "the token is not valid for staging")


def test_a_token_refused_says_to_ask_an_administrator(fake: FakeServer):
    fake.status = 401

    assert refused(at(fake.server_port))[2] == (
        "Ask an administrator of staging for a new token (fcon tokens add, on its server), "
        "then set FCON_ENV_STAGING_TOKEN."
    )


def test_the_servers_refusal_is_given_as_it_said_it(fake: FakeServer):
    error = {"code": "not-allowed", "message": "only an operator or above may retry tasks", "fix": "Ask."}
    fake.status, fake.body = 403, json.dumps({"error": error}).encode()

    assert refused(at(fake.server_port)) == ("not-allowed", "only an operator or above may retry tasks", "Ask.")


@pytest.mark.parametrize(
    ("status", "body"), [(200, b"<html></html>"), (200, b"[1]"), (404, b"<html></html>"), (500, b'{"error": 1}')]
)
def test_an_answer_not_of_the_apis_form_is_unexpected(fake: FakeServer, status: int, body: bytes):
    fake.status, fake.body = status, body

    assert refused(at(fake.server_port))[0] == "unexpected-answer"


def test_a_server_out_of_reach_is_said(free_port: int):
    assert refused(at(free_port))[:2] == ("cannot-reach", f"cannot reach staging at http://127.0.0.1:{free_port}")


def test_a_server_that_does_not_answer_in_time_is_said(silent_port: int):
    assert refused(at(silent_port), timeout_s=0.2)[:2] == ("no-answer", "staging did not answer within 0.2 seconds")


@pytest.mark.parametrize(
    "raw",
    [b"not http at all\r\n\r\n", b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n{}"],
    ids=["bad-status-line", "cut-short"],
)
def test_an_answer_broken_off_or_not_http_is_unexpected(fake: FakeServer, raw: bytes):
    fake.raw = raw

    assert refused(at(fake.server_port))[0] == "unexpected-answer"


CUT_SHORT_REFUSAL = b"HTTP/1.1 403 Forbidden\r\nContent-Type: application/json\r\nContent-Length: 100\r\n\r\n{}"


def test_a_refusal_broken_off_is_unexpected(fake: FakeServer):
    fake.raw = CUT_SHORT_REFUSAL

    assert refused(at(fake.server_port))[0] == "unexpected-answer"


def test_a_refusal_that_falls_silent_is_no_answer(fake: FakeServer):
    fake.raw, fake.then = CUT_SHORT_REFUSAL, "hold"

    assert refused(at(fake.server_port), timeout_s=0.2)[0] == "no-answer"


@pytest.mark.parametrize("status", [b"200 OK", b"403 Forbidden"])
def test_an_answer_whose_connection_is_reset_is_a_finding(fake: FakeServer, status: bytes):
    fake.raw, fake.then = b"HTTP/1.1 " + status + b"\r\nContent-Length: 100\r\n\r\n{}", "reset"

    assert refused(at(fake.server_port))[0] in {"cannot-reach", "unexpected-answer"}


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1:notaport", "https://" + "a" * 64 + ".example.com"], ids=["bad-port", "bad-host"]
)
def test_an_address_that_cannot_be_called_cannot_be_reached(url: str):
    assert refused(Environment("staging", url, TOKEN))[0] == "cannot-reach"


def test_a_token_that_cannot_be_sent_is_never_shown(fake: FakeServer):
    with pytest.raises(UsedWronglyError) as raised:
        call(Environment("staging", f"http://127.0.0.1:{fake.server_port}", "fcon_firsthalf\nsecondhalf"), "GET", "/")

    assert "firsthalf" not in repr(raised.value.finding)


def test_a_server_out_of_reach_is_said_by_its_origin_alone(free_port: int):
    environment = Environment("staging", f"http://127.0.0.1:{free_port}/fcon", TOKEN)

    assert refused(environment)[1] == f"cannot reach staging at http://127.0.0.1:{free_port}"


def test_an_unexpected_answer_names_the_origin_alone(fake: FakeServer):
    fake.body = b"[1]"
    environment = Environment("staging", f"http://127.0.0.1:{fake.server_port}/fcon", TOKEN)

    assert refused(environment)[2] == (
        f"Check that http://127.0.0.1:{fake.server_port} is the address of a Feather Connect server of this version."
    )


def test_a_call_to_this_machine_never_goes_through_a_proxy(
    fake: FakeServer, proxy: FakeServer, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{proxy.server_port}")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)

    call(at(fake.server_port), "GET", "/api/v1/status")

    assert (fake.paths, proxy.paths) == (["/api/v1/status"], [])


@pytest.mark.parametrize("status", [200, 403])
def test_an_answer_over_5_mb_is_unexpected(fake: FakeServer, status: int):
    error = {"code": "not-allowed", "message": "x" * 5_000_000, "fix": "Ask."}
    fake.status, fake.body = status, json.dumps({"error": error}).encode()

    assert refused(at(fake.server_port))[0] == "unexpected-answer"


def test_control_characters_in_the_servers_text_are_dropped(fake: FakeServer):
    fake.body = json.dumps({"flows": [{"name": "shop\x1b[2J.orders\r\x07\u009b-sync"}]}).encode()

    assert call(at(fake.server_port), "GET", "/api/v1/status") == {"flows": [{"name": "shop[2J.orders-sync"}]}


def test_a_newline_in_the_servers_text_is_kept(fake: FakeServer):
    fake.body = json.dumps({"message": "first line\nsecond line"}).encode()

    assert call(at(fake.server_port), "GET", "/api/v1/status") == {"message": "first line\nsecond line"}


def test_control_characters_in_the_servers_refusal_are_dropped(fake: FakeServer):
    error = {"code": "not-allowed\x1b[0m", "message": "only an operator\x1b]0;title\x07 may", "fix": "Ask.\x9b"}
    fake.status, fake.body = 403, json.dumps({"error": error}).encode()

    assert refused(at(fake.server_port)) == ("not-allowed[0m", "only an operator]0;title may", "Ask.")


def test_an_answer_nested_too_deep_to_read_is_unexpected(fake: FakeServer):
    fake.body = b"[" * 200_000 + b"]" * 200_000

    assert refused(at(fake.server_port))[0] == "unexpected-answer"


def test_the_servers_text_is_cleaned_at_any_depth(fake: FakeServer):
    fake.body = b'{"a": ' + b"[" * 2_000 + b'"x\\u001b"' + b"]" * 2_000 + b"}"

    assert "\x1b" not in json.dumps(call(at(fake.server_port), "GET", "/"), ensure_ascii=False)


@pytest.mark.parametrize(
    ("command", "body"),
    [
        ("status", b'{"flows": [{"name": "shop.orders-sync"}]}'),
        ("status", b'{"flows": 5}'),
        ("status", b'{"flows": [{"name": "a", "last_run_state": "failed", "last_run_at": "yesterday"}]}'),
        ("runs", b'{"runs": [{"id": "1"}]}'),
        ("runs", b'{"runs": ["a run"]}'),
    ],
    ids=["missing-key", "not-a-list", "not-a-time", "run-missing-key", "run-not-an-object"],
)
def test_a_command_given_an_answer_of_another_shape_says_it_is_unexpected(
    fake: FakeServer, fcon: Callable[..., tuple[int, str]], monkeypatch: pytest.MonkeyPatch, command: str, body: bytes
):
    monkeypatch.setenv("FCON_ENV_STAGING_URL", f"http://127.0.0.1:{fake.server_port}")
    monkeypatch.setenv("FCON_ENV_STAGING_TOKEN", TOKEN)
    fake.body = body

    code, output = fcon(command, "--env", "staging", "--json")

    assert (code, json.loads(output)["findings"][0]["code"]) == (2, "unexpected-answer")


# -- a file put, as fcon publish sends a package file ------------------------------


@pytest.fixture
def a_file(tmp_path: Path) -> Path:
    """A file of 20 MB, more than the sockets between two processes on this machine hold."""
    path = tmp_path / "shop-flows-1.3.fcon"
    path.write_bytes(bytes(range(256)) * 78_125)
    return path


def put(environment: Environment, path: Path, timeout_s: float = 5) -> dict[str, object]:
    with path.open("rb") as body:
        return put_file(
            environment, "/api/v1/packages/shop-flows/1.3", body, {"X-Fcon-Checksum": "c" * 64}, timeout_s=timeout_s
        )


def test_a_file_is_put_as_the_body_with_its_length(fake: FakeServer, a_file: Path):
    put(at(fake.server_port), a_file)

    [(headers, body)] = fake.put
    assert (fake.paths, headers["Content-Length"], body == a_file.read_bytes()) == (
        ["/api/v1/packages/shop-flows/1.3"],
        str(a_file.stat().st_size),
        True,
    )


def test_a_file_is_put_with_the_token_and_the_headers_given(fake: FakeServer, a_file: Path):
    put(at(fake.server_port), a_file)

    [(headers, _)] = fake.put
    assert (headers["Authorization"], headers["X-Fcon-Checksum"], "Transfer-Encoding" in headers) == (
        f"Bearer {TOKEN}",
        "c" * 64,
        False,
    )


def test_the_answer_to_a_file_put_is_the_json_object_the_server_sent(fake: FakeServer, a_file: Path):
    fake.body = b'{"package": "shop-flows", "already": false}'

    assert put(at(fake.server_port), a_file) == {"package": "shop-flows", "already": False}


def test_a_refusal_answered_before_the_file_is_read_is_given_as_the_server_said_it(fake: FakeServer, a_file: Path):
    error = {"code": "publish-size", "message": "the file has 20 MB, and a file may have at most 1 MB", "fix": "Ask."}
    fake.reads_body, fake.status, fake.body = False, 413, json.dumps({"error": error}).encode()

    with pytest.raises(UsedWronglyError) as raised:
        put(at(fake.server_port), a_file)

    finding = raised.value.finding
    assert (finding.code, finding.message, finding.fix) == (error["code"], error["message"], "Ask.")


def test_a_redirect_of_a_file_put_is_never_followed(fake: FakeServer, a_file: Path):
    fake.status, fake.headers = 307, (("Location", f"http://127.0.0.1:{fake.server_port}/elsewhere"),)

    with pytest.raises(UsedWronglyError) as raised:
        put(at(fake.server_port), a_file)

    assert (raised.value.finding.code, fake.paths) == ("redirect-refused", ["/api/v1/packages/shop-flows/1.3"])


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_a_file_put_to_a_server_out_of_reach_is_said(free_port: int, a_file: Path, scheme: str):
    with pytest.raises(UsedWronglyError) as raised:
        put(Environment("staging", f"{scheme}://127.0.0.1:{free_port}", TOKEN), a_file)

    assert raised.value.finding.code == "cannot-reach"
