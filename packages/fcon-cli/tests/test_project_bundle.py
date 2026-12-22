"""Tests of downloading a library's wheel for `fcon build --bundle`: HTTPS or this machine only, no redirect to another host, capped at the lock's size (#65; design decision 2).

Each test starts a server on 127.0.0.1 that answers as the test needs; no test reaches the network.
"""

import socket
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from fcon_cli.project.bundle import DownloadError, fetch_wheel

type Answer = Callable[[BaseHTTPRequestHandler], None]


def answering(answer: Answer) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            answer(self)

        def log_message(self, format: str, *args: object) -> None:
            return

    return Handler


@pytest.fixture
def serve() -> Iterator[Callable[[Answer], str]]:
    """A starter of a server on 127.0.0.1 that answers every request with `answer`; gives its address."""
    servers: list[tuple[ThreadingHTTPServer, threading.Thread]] = []

    def start(answer: Answer) -> str:
        server = ThreadingHTTPServer(("127.0.0.1", 0), answering(answer))
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        servers.append((server, thread))
        return f"http://127.0.0.1:{server.server_address[1]}"

    yield start
    for server, thread in servers:
        server.shutdown()
        thread.join()
        server.server_close()


def sending(content: bytes) -> Answer:
    def answer(request: BaseHTTPRequestHandler) -> None:
        request.send_response(200)
        request.send_header("Content-Length", str(len(content)))
        request.end_headers()
        request.wfile.write(content)

    return answer


def redirecting(to: str) -> Answer:
    def answer(request: BaseHTTPRequestHandler) -> None:
        if request.path == "/moved.whl":
            sending(b"the moved wheel")(request)
            return
        request.send_response(302)
        request.send_header("Location", to)
        request.send_header("Content-Length", "0")
        request.end_headers()

    return answer


def test_a_wheel_is_written_where_asked(serve: Callable[[Answer], str], tmp_path: Path) -> None:
    address = serve(sending(b"a wheel"))
    fetch_wheel(f"{address}/tidy_dates-2.1-py3-none-any.whl", tmp_path / "tidy.whl", 7)
    assert (tmp_path / "tidy.whl").read_bytes() == b"a wheel"


def test_a_redirect_on_the_same_host_is_followed(serve: Callable[[Answer], str], tmp_path: Path) -> None:
    address = serve(redirecting("/moved.whl"))
    fetch_wheel(f"{address}/tidy.whl", tmp_path / "tidy.whl", None)
    assert (tmp_path / "tidy.whl").read_bytes() == b"the moved wheel"


def test_a_redirect_to_another_host_is_refused(serve: Callable[[Answer], str], tmp_path: Path) -> None:
    address = serve(redirecting("http://localhost:9/tidy.whl"))
    with pytest.raises(DownloadError) as raised:
        fetch_wheel(f"{address}/tidy.whl", tmp_path / "tidy.whl", None)
    assert str(raised.value) == "it redirected to another host, localhost"


def test_a_plain_http_address_on_another_machine_is_refused(tmp_path: Path) -> None:
    with pytest.raises(DownloadError) as raised:
        fetch_wheel("http://files.example.org/tidy.whl", tmp_path / "tidy.whl", None)
    assert str(raised.value) == "its address is neither HTTPS nor on this machine"


def test_a_wheel_larger_than_the_lock_says_is_refused(serve: Callable[[Answer], str], tmp_path: Path) -> None:
    address = serve(sending(b"a much larger wheel"))
    with pytest.raises(DownloadError) as raised:
        fetch_wheel(f"{address}/tidy.whl", tmp_path / "tidy.whl", 7)
    assert str(raised.value) == "it sent more than the lock's 7 bytes"


def test_an_error_answer_is_named(serve: Callable[[Answer], str], tmp_path: Path) -> None:
    address = serve(lambda request: request.send_error(404))
    with pytest.raises(DownloadError) as raised:
        fetch_wheel(f"{address}/tidy.whl", tmp_path / "tidy.whl", None)
    assert str(raised.value) == "it answered 404"


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_a_server_that_cannot_be_reached_is_named(tmp_path: Path, scheme: str) -> None:
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]  # nothing listens on it once the socket is closed
    with pytest.raises(DownloadError) as raised:
        fetch_wheel(f"{scheme}://127.0.0.1:{port}/tidy.whl", tmp_path / "tidy.whl", None)
    assert str(raised.value) == "it could not be reached"
