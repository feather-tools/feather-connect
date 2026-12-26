"""The shared web client keeps every header an answer repeats, and retries a call cut short (sap-s4-cpi-writes, design 6, 3c).

SAP sends several `Set-Cookie` headers, its session id and `sap-usercontext`: an answer's
headers join a name's repeated values, `set-cookie`'s with a line break, since a cookie's
`Expires` holds a comma, any other's with `, `. Both a success and a refusal keep them. The tests
call a local web API that answers with repeated headers.
"""

import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from fcon_sdk.boundary.web import WebClient
from fcon_sdk.changes import Retry

SESSION = "SAP_SESSIONID_ERP1_100=s3ss10n; path=/; expires=Sat, 26 Dec 2026 10:00:00 GMT"
CONTEXT = "sap-usercontext=sap-client=100; path=/"


class _Answers(BaseHTTPRequestHandler):
    """`/ok` answers 200 and `/refused` 403, each with two `Set-Cookie` and two `X-Part` headers."""

    def do_GET(self) -> None:  # noqa: V105  # http.server calls it
        if self.path == "/dropped":  # the call taken, then the connection closed with no answer
            self.close_connection = True
            return
        if self.path in ("/cut", "/cut-refusal"):  # an answer promising more body than it sends
            self.send_response(200 if self.path == "/cut" else 400)
            self.send_header("Content-Length", "100")
            self.end_headers()
            self.wfile.write(b"part")
            self.close_connection = True
            return
        self.send_response(200 if self.path == "/ok" else 403)
        for name, value in (("Set-Cookie", SESSION), ("Set-Cookie", CONTEXT), ("X-Part", "a"), ("X-Part", "b")):
            self.send_header(name, value)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:  # the base class's name
        """Keeps the test's output quiet."""


@pytest.fixture(scope="module")
def address() -> Iterator[str]:
    """The local web API's address, for the module's tests."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Answers)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("path", ["/ok", "/refused"])
def test_an_answers_cookies_are_kept_one_per_line(address: str, path: str):
    answer = WebClient().request("GET", f"{address}{path}")

    assert answer.headers["set-cookie"] == f"{SESSION}\n{CONTEXT}"


@pytest.mark.parametrize("path", ["/ok", "/refused"])
def test_an_answers_other_repeated_header_is_joined_by_a_comma(address: str, path: str):
    answer = WebClient().request("GET", f"{address}{path}")

    assert answer.headers["x-part"] == "a, b"


@pytest.mark.parametrize(
    ("path", "error"),
    [("/dropped", "RemoteDisconnected"), ("/cut", "IncompleteRead"), ("/cut-refusal", "IncompleteRead")],
)
def test_a_call_answered_with_no_whole_answer_is_retried(address: str, path: str, error: str):
    with pytest.raises(Retry, match=f"GET 127.0.0.1 gave no whole answer: {error}"):
        WebClient().request("GET", f"{address}{path}")
