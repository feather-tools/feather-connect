"""A stub shop API for the call-budgets scenarios (openspec/changes/call-budgets): a plain HTTP
server of the scenario's own on 127.0.0.1 and a free port, run on a thread like
support/hub_receiver.py, closed when the scenario ends.

The test package's code (pages/budget_project.py) calls it through the product's shared web
client, so every call counts against the budget "shop-api". It answers every GET with 200 and a
small JSON object naming the path, so the package builds its records from what it asked; and
every POST to `/stock/<sku>` with 200, applying a stock change once per idempotency key (the
`Idempotency-Key` header), as a shop that takes such keys does: a change sent again is answered
but not applied again.

It keeps every call it gets, with the time it arrived (the machine's clock, in seconds since
the epoch, UTC), so a step can count the calls in all, in each second of the clock and per stock
change. The database the product counts its windows by runs on the same machine, so a second
here is the product's second.
"""

import json
import threading
import time
from collections import Counter
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STOCK_PATH = "/stock/"  # where a stock change is posted: /stock/<sku>
KEY_HEADER = "idempotency-key"  # names in lower case
MAX_BODY_BYTES = 64 * 1024  # a stock change is a small JSON object


@dataclass(frozen=True)
class Call:
    """One call the shop got: its method, path, idempotency key (None without one), and when it arrived."""

    method: str
    path: str
    key: str | None
    at: float  # seconds since the epoch, UTC

    def __repr__(self):
        return "%s %s at %.3f" % (self.method, self.path, self.at)


class ShopApi:
    """The scenario's stub shop: started on first use, answering every call, keeping each."""

    def __init__(self):
        self._server = None
        self._calls = []
        self._applied = {}  # idempotency key -> the stock change (sku) it applied
        self._lock = threading.Lock()

    def address(self):
        """Its address (`http://127.0.0.1:<port>`); starts it if needed."""
        if self._server is None:
            self._start()
        return "http://127.0.0.1:%d" % self._server.server_address[1]

    # -- what it got ------------------------------------------------------------------------

    def calls(self, starting=""):
        """Every call it got so far whose path starts with `starting`, oldest first."""
        with self._lock:
            return [call for call in self._calls if call.path.startswith(starting)]

    def most_in_one_second(self, starting=""):
        """The most calls (whose path starts with `starting`) that arrived in one second of the clock; 0 for none."""
        seconds = Counter(int(call.at) for call in self.calls(starting))
        return max(seconds.values(), default=0)

    def paths_called_more_than_once(self, starting=""):
        """The paths (starting with `starting`) called more than once, each with how often."""
        counted = Counter(call.path for call in self.calls(starting))
        return {path: times for path, times in counted.items() if times > 1}

    def stock_applied(self):
        """How often each stock change (by its sku) was applied: once per idempotency key it got."""
        with self._lock:
            return Counter(self._applied.values())

    # -- answering ---------------------------------------------------------------------------

    def _keep(self, call):
        """Keeps a call; for a stock change not seen before, applies it. Whether it applied it now."""
        with self._lock:
            self._calls.append(call)
            if call.method != "POST" or call.key is None or call.key in self._applied:
                return False
            self._applied[call.key] = call.path[len(STOCK_PATH) :]
            return True

    def _start(self):
        """Starts the server on a free port of 127.0.0.1, on a thread of its own."""
        shop = self

        class Handler(BaseHTTPRequestHandler):
            """Answers every GET and every stock change posted, keeping each call."""

            def _answer(self, status, value):
                body = json.dumps(value).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                """Keeps the call; answers 200 naming the path."""
                shop._keep(Call("GET", self.path, None, time.time()))
                self._answer(200, {"path": self.path})

            def do_POST(self):
                """Keeps the call; a stock change is applied once per idempotency key, every other path is 404."""
                length = min(int(self.headers.get("Content-Length") or 0), MAX_BODY_BYTES)
                if length:
                    self.rfile.read(length)
                key = self.headers.get(KEY_HEADER)
                applied = shop._keep(Call("POST", self.path, key, time.time()))
                if not self.path.startswith(STOCK_PATH):
                    self._answer(404, {"error": "no such path"})
                    return
                self._answer(200, {"applied": applied})

            def log_message(self, format, *args):
                """Says nothing: the steps report what it got."""

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)  # a free port, chosen by the system
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, name="shop-api", daemon=True).start()

    def close(self):
        """Stops the server, if it was started."""
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
