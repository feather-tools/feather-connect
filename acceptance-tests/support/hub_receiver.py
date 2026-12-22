"""A receiver that stands in for the hub when a simulated system pushes a
webhook to it (openspec/changes/erp-simulator, "Price changes pushed to
the hub"): a plain HTTP server of the scenario's own on 127.0.0.1 and a free
port, run on a thread, that keeps every POST it gets and answers each with
202 Accepted. The steps give its address to the simulator as a setting and
ask it what it got; it is closed when the scenario ends (environment.py).
It never calls anything itself.

A push is signed (openspec/changes/connector-sap-s4-cpi, design decision 10) with the header
`X-Fcon-Signature: sha256=<hex HMAC-SHA256 of the exact body>` under the webhook secret, as the
hub's webhook receiver checks it; a push can say whether it was signed with a given secret.
"""

import hashlib
import hmac
import json
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

WEBHOOK_PATH = "/webhooks/erp-1"  # where the receiver's address points; any path is kept
ANSWER_STATUS = 202  # what it answers every push with, so a test can tell its answer from another
ANSWER_PHRASE = "Accepted"
MAX_BODY_BYTES = 1_000_000  # a push is a small JSON object; anything bigger is cut
SIGNATURE_HEADER = "X-Fcon-Signature"
SIGNATURE_PREFIX = "sha256="


@dataclass
class Push:
    """One POST the receiver got: its path, its headers (names in lower case) and its body."""

    path: str
    headers: dict
    body: bytes

    def json(self):
        """The body as JSON, or None when it is not a JSON object."""
        try:
            value = json.loads(self.body.decode("utf-8"))
        except UnicodeDecodeError, ValueError:
            return None
        return value if isinstance(value, dict) else None

    def header(self, name):
        """The value of the header `name` (any case), or None when it was not sent."""
        return self.headers.get(name.lower())

    def signed_with(self, secret):
        """Whether the push was signed with `secret`: its signature header is the HMAC-SHA256 of its exact body."""
        expected = SIGNATURE_PREFIX + hmac.new(secret.encode("utf-8"), self.body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(self.header(SIGNATURE_HEADER) or "", expected)

    def __repr__(self):
        return "POST %s %s %s" % (self.path, self.headers, self.body[:400])


class HubReceiver:
    """The scenario's stand-in for the hub: started on first use, keeps each push."""

    def __init__(self):
        self._server = None
        self._thread = None
        self._pushes = []
        self._arrived = threading.Condition()

    def address(self):
        """The full webhook address the simulator is to push to; starts the receiver if needed."""
        if self._server is None:
            self._start()
        return "http://127.0.0.1:%d%s" % (self._server.server_address[1], WEBHOOK_PATH)

    def answer(self):
        """What it answers every push with, as a status and its phrase ("202 Accepted")."""
        return "%d %s" % (ANSWER_STATUS, ANSWER_PHRASE)

    def pushes(self):
        """Every push it got so far, oldest first."""
        with self._arrived:
            return list(self._pushes)

    def wait_for(self, matches, seconds):
        """The first push for which `matches(push)` is true, waiting up to
        `seconds` for it; None when none came in that time.
        """
        deadline = time.monotonic() + seconds
        with self._arrived:
            while True:
                for push in self._pushes:
                    if matches(push):
                        return push
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self._arrived.wait(left)

    def _keep(self, push):
        """Keeps a push and wakes whoever waits for one."""
        with self._arrived:
            self._pushes.append(push)
            self._arrived.notify_all()

    def _start(self):
        """Starts the server on a free port of 127.0.0.1, on a thread of its own."""
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            """Keeps each POST and answers it; refuses any other method."""

            def do_POST(self):
                """Keeps the push, then answers 202 Accepted."""
                length = min(int(self.headers.get("Content-Length") or 0), MAX_BODY_BYTES)
                body = self.rfile.read(length) if length else b""
                headers = {name.lower(): value for name, value in self.headers.items()}
                receiver._keep(Push(path=self.path, headers=headers, body=body))
                self.send_response(ANSWER_STATUS, ANSWER_PHRASE)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format, *args):
                """Says nothing: the steps report what it got."""

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)  # a free port, chosen by the system
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, name="hub-receiver", daemon=True)
        self._thread.start()

    def close(self):
        """Stops the server, if it was started."""
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
