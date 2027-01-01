"""A stand-in for the public rates API that the template "currency-rates" reads
(openspec/changes/currency-rates-example): a plain HTTP server of the scenario's own on 127.0.0.1 and a
free port, run on a thread like support/shop_api.py, closed when the scenario ends.

It answers `GET /v2/rates?base=USD&quotes=INR,...&from=<day>` in the shape Frankfurter documents: a list of
`{"date", "base", "quote", "rate"}`, one for each day from the one asked for on. The rates are the
scenario's own, made up, and only the rupee's, so a call that doesn't ask for dollars in rupees gets none;
any other path is "not found" (404). It keeps the day each call asked from.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

RATES_PATH = "/v2/rates"
DOLLAR, RUPEE = "USD", "INR"


class RatesApi:
    """The scenario's rates API: started on first use, giving the rupee rates it was told, by day."""

    def __init__(self):
        self._server = None
        self._rupees = {}  # {day, such as "2026-12-30": what 1 dollar is worth in rupees}
        self.asked_from = []  # the day each call asked from, in order

    def address(self):
        """Its address (`http://127.0.0.1:<port>`); starts it if needed."""
        if self._server is None:
            self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
            threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return "http://127.0.0.1:%d" % self._server.server_address[1]

    def give(self, day, rupees):
        """From now on, the dollar is worth `rupees` for `day`, corrected if the day had a rate."""
        self._rupees = {**self._rupees, day: float(rupees)}

    def _answer(self, query):
        """The rates a call asked for, as the API lists them; the day it asked from kept."""
        day = query["from"][0]
        self.asked_from.append(day)
        if query["base"] != [DOLLAR] or RUPEE not in query["quotes"][0].split(","):
            return []
        return [{"date": each, "base": DOLLAR, "quote": RUPEE, "rate": rate}
                for each, rate in sorted(self._rupees.items()) if each >= day]  # fmt: skip

    def _handler(self):
        """The handler class of this API's server."""
        api = self

        class Handler(BaseHTTPRequestHandler):
            """Answers a call from the API's rates."""

            def do_GET(self):  # noqa: N802 - the standard library's name
                """The rates asked for, or "not found" for another path."""
                address = urlsplit(self.path)
                found = address.path == RATES_PATH
                body = json.dumps(api._answer(parse_qs(address.query)) if found else {"status": 404}).encode()
                self.send_response(200 if found else 404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                """Prints nothing."""

        return Handler

    def close(self):
        """Stops it, if it was started."""
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
