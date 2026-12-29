"""A token address of the scenario's own, standing in for a system's accounts server where the
simulators' own don't behave as a scenario needs (openspec/changes/oauth2-tokens, design
decision 11): a plain HTTP server on 127.0.0.1 and a free port, run on a thread, like
support/hub_receiver.py, closed when the scenario ends.

It answers the token calls the hub makes, as a scenario has set it to answer (`answer_as`):

- FORWARD (the default): passes the call on to the simulated system's own token address
  (POS 1's), each refresh token it knows replaced by the system's own, so the access token it
  gives back is one the system takes. A refresh token it does not know goes on as it came.
- ROTATING: as FORWARD, with a new refresh token of its own in each answer, which it takes
  from then on in place of the system's.
- BUSY: 503, as a busy accounts server answers.
- SHORT_LIVED: as FORWARD, the access token said to last 300 seconds.
- CLIENT_REFUSED: 400 `{"error": "invalid_client"}`, the client not accepted.
- REFUSED: 400 `{"error": "invalid_code"}`, a refusal in a code no standard names, which the hub
  shows as "the system refused the sign-in".
- ACCOUNTS: its own accounts server, for a system that has none (support/json_shop.py): an access token
  of its own making for the client details and refresh token named with `signs_in`, sent in a
  basic header or in the form; 400 `{"error": "invalid_client"}` or `invalid_grant` for any other.
- TURNED_DOWN: 200 with an access token of its own making, which the system always turns down.

It keeps every call it gets, of any method (`calls`), so a second one serves as "another
address" a package's code asks for a page at. It never logs a value; it keeps the forms the hub
sent and the tokens it gave back only in memory, for the steps to ask which refresh token a
sign-in sent, and to look for an access token where none may be held in plain.
"""

import base64
import json
import secrets
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN_PATH = "/oauth/token"  # the path of its token address; any path is answered and kept
PAGE_PATH = "/elsewhere/api/bills"  # the page a package's code may be made to ask for at it
FORWARD, ROTATING, BUSY, SHORT_LIVED = "forward", "rotating", "busy", "short-lived"
CLIENT_REFUSED, REFUSED, TURNED_DOWN = "client-refused", "refused", "turned-down"
ACCOUNTS = "accounts"
MODES = (FORWARD, ROTATING, BUSY, SHORT_LIVED, CLIENT_REFUSED, REFUSED, TURNED_DOWN, ACCOUNTS)
SHORT_LIFETIME_S = 300  # the 5 minutes the hub refuses (B9)
TOKEN_LIFETIME_S = 3600  # what a token it makes up says it lasts
MAX_BODY_BYTES = 64 * 1024  # a token call is a small form
UPSTREAM_TIMEOUT_S = 10


@dataclass
class TokenCall:
    """One call the stand-in got: its method, path, form (for a POST), and what it answered."""

    method: str
    path: str
    form: dict = field(default_factory=dict)
    status: int | None = None
    refresh_token_given: str | None = None  # the new refresh token its answer gave, when it gave one
    access_token_given: str | None = None  # the access token its answer gave, when it gave one

    def __repr__(self):
        return "%s %s -> %s" % (self.method, self.path, self.status)


class TokenAddress:
    """The scenario's stand-in token address: started on first use, answering as its mode says, keeping each call."""

    def __init__(self, upstream=None, system_refresh_token=None):
        """`upstream` is the system's own token address calls are passed on to; `system_refresh_token` the one it takes."""
        self.upstream = upstream
        self.system_refresh_token = system_refresh_token
        self.mode = FORWARD
        self._client = None  # (id, secret) it signs in, as its own accounts server
        self._refresh_token = None  # the refresh token that client must send; None: its details are enough
        self._known = set()  # refresh tokens it replaces by the system's when it passes a call on
        self._calls = []
        self._lock = threading.Lock()
        self._server = None

    # -- what a scenario sets ------------------------------------------------------------

    def answer_as(self, mode):
        """From now on, every token call is answered as `mode` says (one of MODES)."""
        if mode not in MODES:
            raise ValueError("no mode %r: one of %s" % (mode, ", ".join(MODES)))
        self.mode = mode

    def signs_in(self, client_id, client_secret, refresh_token=None):
        """From now on it is its own accounts server (ACCOUNTS): a token for these client details, sent with
        `refresh_token` when one is given."""
        self._client, self._refresh_token = (client_id, client_secret), refresh_token
        self.answer_as(ACCOUNTS)

    def takes(self, refresh_token):
        """A refresh token of its own it takes in place of the system's when it passes a call on."""
        self._known.add(refresh_token)

    # -- where it answers ------------------------------------------------------------------

    def address(self):
        """Its token address (`http://127.0.0.1:<port>/oauth/token`); starts it if needed."""
        return self._origin() + TOKEN_PATH

    def page_address(self):
        """An address at it a package's code can be made to ask for a page at."""
        return self._origin() + PAGE_PATH

    def _origin(self):
        if self._server is None:
            self._start()
        return "http://127.0.0.1:%d" % self._server.server_address[1]

    # -- what it got -------------------------------------------------------------------------

    def calls(self):
        """Every call it got so far, oldest first."""
        with self._lock:
            return list(self._calls)

    def token_calls(self):
        """The token calls (POSTs) it got so far, oldest first."""
        return [call for call in self.calls() if call.method == "POST"]

    def refresh_tokens_given(self):
        """The new refresh tokens its answers gave, oldest first."""
        return [call.refresh_token_given for call in self.calls() if call.refresh_token_given]

    def access_tokens_given(self):
        """The access tokens its answers gave, oldest first."""
        return [call.access_token_given for call in self.calls() if call.access_token_given]

    # -- answering ---------------------------------------------------------------------------

    def _own_answer(self, form, authorization):
        """As its own accounts server: (status, JSON answer) for the client details and the grant a call sends."""
        basic = base64.b64encode(("%s:%s" % self._client).encode("utf-8")).decode("ascii")
        in_form = (form.get("client_id"), form.get("client_secret"))
        if authorization != "Basic " + basic and in_form != self._client:
            return 400, {"error": "invalid_client"}
        grant = "client_credentials" if self._refresh_token is None else "refresh_token"
        if form.get("grant_type") != grant or form.get("refresh_token") != self._refresh_token:
            return 400, {"error": "invalid_grant"}
        return 200, self._made_up()

    @staticmethod
    def _made_up():
        """An answer giving an access token of its own making."""
        made_up = "made-up-%s" % secrets.token_urlsafe(32)
        return {"access_token": made_up, "expires_in": TOKEN_LIFETIME_S, "token_type": "Bearer"}

    def _answer(self, form, authorization=None):
        """(status, JSON answer, refresh token given) for a token call carrying `form`, as the mode says."""
        if self.mode == ACCOUNTS:
            return *self._own_answer(form, authorization), None
        if self.mode == BUSY:
            return 503, {"error": "temporarily_unavailable"}, None
        if self.mode == CLIENT_REFUSED:
            return 400, {"error": "invalid_client"}, None
        if self.mode == REFUSED:
            return 400, {"error": "invalid_code"}, None
        if self.mode == TURNED_DOWN:
            return 200, self._made_up(), None
        status, answer = self._pass_on(form)
        given = None
        if status == 200 and self.mode == SHORT_LIVED:
            answer["expires_in"] = SHORT_LIFETIME_S
        if status == 200 and self.mode == ROTATING:
            given = "rotated-%s" % secrets.token_hex(12)
            self.takes(given)
            answer["refresh_token"] = given
        return status, answer, given

    def _pass_on(self, form):
        """The system's own token address's answer to `form`, a refresh token it knows replaced by the system's."""
        sent = dict(form)
        if sent.get("refresh_token") in self._known:
            sent["refresh_token"] = self.system_refresh_token
        body = urllib.parse.urlencode(sent).encode("ascii")
        request = urllib.request.Request(  # noqa: S310 - the simulator's own http address
            self.upstream, data=body, headers={"Content-Type": "application/x-www-form-urlencoded"}, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=UPSTREAM_TIMEOUT_S) as answer:  # noqa: S310
                return answer.status, json.loads(answer.read() or b"{}")
        except urllib.error.HTTPError as refused:
            with refused:
                return refused.code, json.loads(refused.read() or b"{}")

    def _keep(self, call):
        with self._lock:
            self._calls.append(call)

    def _start(self):
        """Starts the server on a free port of 127.0.0.1, on a thread of its own."""
        stand_in = self

        class Handler(BaseHTTPRequestHandler):
            """Answers a token call as the mode says; keeps every call of any method."""

            def do_POST(self):
                """A token call: its form kept, then answered as the mode says."""
                length = min(int(self.headers.get("Content-Length") or 0), MAX_BODY_BYTES)
                text = self.rfile.read(length).decode("utf-8", errors="replace") if length else ""
                form = dict(urllib.parse.parse_qsl(text))
                call = TokenCall("POST", self.path, form)
                status, answer, given = stand_in._answer(form, self.headers.get("Authorization"))
                call.status, call.refresh_token_given = status, given
                if status == 200 and isinstance(answer.get("access_token"), str):
                    call.access_token_given = answer["access_token"]
                stand_in._keep(call)
                self._send(status, answer)

            def do_GET(self):
                """Any other page: kept, and answered with an empty list of bills."""
                stand_in._keep(TokenCall("GET", self.path, status=200))
                self._send(200, {"bills": [], "has_more": False})

            def _send(self, status, answer):
                body = json.dumps(answer).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                """Says nothing: the steps report what it got."""

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)  # a free port, chosen by the system
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, name="token-address", daemon=True).start()

    def close(self):
        """Stops the server, if it was started."""
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
