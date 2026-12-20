"""The shop's webhook (webhooks): the shop's system, or a stranger, posting
events to the hub's address for the orders, and the operator setting the
webhook's secret.

The hub's address for a dataset is `POST /hooks/<dataset's full name>`
(webhooks design decision 1). A request is signed with the header
`X-Fcon-Signature: sha256=<hex HMAC-SHA256 of the exact body>` under the
secret (decision 2); its body is one event or a JSON list of them, in the shape
`fcon data push` reads (pages/event_commands.py builds them). The hub answers
`202 {"taken": n, "repeated": m}`; `401 {"error": "not-signed"}` for every
refusal before a good signature (decision 4); `413` for a body over 1 MiB
(decision 5); `400` naming the event by its place ("event 2: ...") when a
signed request holds one it cannot take.

The webhook's secret is the secret "shop_webhook" of the connection
"shop-orders" (decision 3), set with `fcon connections set-secret`
(pages/connection_commands.py). Its log, logger `fcon.webhooks`, says why it
refused a request; the server's log file is read through pages/server_log.py.

The request is sent with the standard library, byte for byte, so the body
signed is the body sent. The address, header, scheme, answers' keys, statuses
and the log's words live here; the steps only ask questions.
"""

import hashlib
import hmac
import http.client
import json
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from pages import event_commands as ec
from pages import events_project as ep

HOOKS_PATH = "/hooks/%s"
SIGNATURE_HEADER = "X-Fcon-Signature"
SIGNATURE_PREFIX = "sha256="
CONTENT_TYPE = "application/json"

# The secrets the scenarios sign with: the one the operator set, and another.
SHOP_SECRET = "whsec-0f-the-shop-0001"
OTHER_SECRET = "whsec-0f-a-stranger-0002"

# The hub's answers.
TAKEN_STATUS, NOT_SIGNED_STATUS, TOO_LARGE_STATUS, REFUSED_STATUS = 202, 401, 413, 400
TAKEN, REPEATED, ERROR = "taken", "repeated", "error"
NOT_SIGNED = "not-signed"
EVENT_AT = "event %d"  # how a refusal names an event, by its place from 1
NO_ID = "id"  # what the refusal of an event without one names

# A request "of 2 MiB": events padded to make it larger.
MIB = 1024 * 1024
PADDING = "x" * 1000
CALL_TIMEOUT_S = 30

# The log line of a refusal because the secret is not set: the logger, and words its message holds.
WEBHOOKS_LOGGER = "fcon.webhooks"
SECRET_WORD = "secret"
NOT_SET_WORDS = ("not set", "no secret")  # either says the secret is missing
LOG_SETTLES_S = 15
POLL_S = 0.5


def signature(body, secret):
    """The header's value for the body signed with the secret: sha256=<hex HMAC-SHA256>."""
    return SIGNATURE_PREFIX + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


@dataclass
class Answer:
    """One answer of the hub to a request: its status, its body, and the event ids the request held."""

    status: int | None
    text: str
    event_ids: list

    def json(self):
        """The body as a JSON object, or {} when it is not one."""
        try:
            value = json.loads(self.text)
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    def __repr__(self):
        return "answer %s %r" % (self.status, self.text[:300])


class ShopWebhook:
    """Requests posted to the orders' webhook, the answers kept, and the operator's secret."""

    def __init__(self, world, project, engine, connections, event_commands, server_log):
        self.world = world
        self.project = project  # pages/events_project.py: the orders' full name
        self.engine = engine  # pages/scenario_engine.py: the server the requests go to
        self.connections = connections  # pages/connection_commands.py: `fcon connections set-secret`
        self.event_commands = event_commands  # pages/event_commands.py: what the inbox holds
        self.server_log = server_log  # pages/server_log.py: the scenario's server's log
        self.answers = []  # every answer, in order

    # -- the operator -------------------------------------------------------------------

    def operator_sets_secret(self):
        """As setup: the operator sets the webhook's secret on its connection, with `fcon connections set-secret`."""
        self.connections.has_set_secret(ep.WEBHOOK_CONNECTION, ep.WEBHOOK_SECRET, SHOP_SECRET)

    # -- sending ------------------------------------------------------------------------

    def _post(self, body, signed_with):
        """POSTs the body to the orders' webhook, signed with the secret (None: unsigned): the hub's answer."""
        self.engine.running()
        address = urlsplit(self.world.base_url)
        path = HOOKS_PATH % self.project.orders_dataset
        headers = {"Content-Type": CONTENT_TYPE}
        if signed_with is not None:
            headers[SIGNATURE_HEADER] = signature(body, signed_with)
        connection = http.client.HTTPConnection(address.hostname, address.port, timeout=CALL_TIMEOUT_S)
        try:
            connection.request("POST", path, body=body, headers=headers)
            response = connection.getresponse()
            return response.status, response.read().decode("utf-8", errors="replace")
        except (ConnectionError, http.client.HTTPException) as error:
            return None, "the connection ended without an answer: %r" % error
        finally:
            connection.close()

    def send(self, events, signed_with=SHOP_SECRET, as_list=None):
        """Sends the events in one request (one event alone as an object, unless as_list): the answer, kept."""
        listed = len(events) != 1 if as_list is None else as_list
        body = json.dumps(events if listed else events[0]).encode("utf-8")
        status, text = self._post(body, signed_with)
        answer = Answer(status, text, [event.get("id") for event in events])
        self.answers.append(answer)
        how = "unsigned" if signed_with is None else ("signed with the secret" if signed_with == SHOP_SECRET
                                                       else "signed with another secret")  # fmt: skip
        self.world.screen.note("POST %s: %d event(s), %d bytes, %s -> %s" % (
            HOOKS_PATH % self.project.orders_dataset, len(events), len(body), how, answer))  # fmt: skip
        return answer

    def send_large(self, size, signed_with=SHOP_SECRET):
        """Sends a list of padded events, more than `size` bytes in all, in one request: the answer, kept."""
        events, length, number = [], 0, 0
        while length <= size:
            event = {"id": ec.new_event_id(), "record": {"order_id": 5000 + number, "status": "paid", "note": PADDING}}
            events.append(event)
            length += len(json.dumps(event)) + 2
            number += 1
        return self.send(events, signed_with, as_list=True)

    # -- the answers --------------------------------------------------------------------

    def _answer(self, which):
        """The answer to the request at `which` (-1: the latest); fails the step when there was none."""
        try:
            return self.answers[which]
        except IndexError:
            raise AssertionError("the scenario sent %d request(s) to the webhook" % len(self.answers)) from None

    def said_taken(self, taken, repeated=None, which=-1):
        """Why the answer (the latest, or `which`) did not say 202 with `taken` taken (and `repeated`), if it did not."""
        answer = self._answer(which)
        body = answer.json()
        if answer.status == TAKEN_STATUS and body.get(TAKEN) == taken and repeated in (None, body.get(REPEATED)):
            return None
        return "expected %d %s, %d taken%s; got %r" % (
            TAKEN_STATUS, TAKEN, taken, "" if repeated is None else ", %d repeated" % repeated, answer)  # fmt: skip

    def refused_not_signed(self):
        """Why the latest answer is not the refusal of a request not signed by the shop, if it is not."""
        answer = self._answer(-1)
        if answer.status == NOT_SIGNED_STATUS and answer.json().get(ERROR) == NOT_SIGNED:
            return None
        return "expected %d %r; got %r" % (NOT_SIGNED_STATUS, {ERROR: NOT_SIGNED}, answer)

    def refused_too_large(self):
        """Why the latest answer is not the refusal of a request too large, if it is not."""
        answer = self._answer(-1)
        return None if answer.status == TOO_LARGE_STATUS else "expected %d; got %r" % (TOO_LARGE_STATUS, answer)

    def refused_event_without_id(self, place):
        """Why the latest answer does not refuse the request, naming the event at `place` and its missing id."""
        answer = self._answer(-1)
        named = EVENT_AT % place
        if answer.status == REFUSED_STATUS and named in answer.text and NO_ID in answer.text.split(named, 1)[1]:
            return None
        return "expected %d naming %r and its %s; got %r" % (REFUSED_STATUS, named, NO_ID, answer)

    def nothing_kept_of_refused(self):
        """Why the inbox holds an event of a request the hub refused, if it does."""
        kept = {event_id: self.event_commands.event_states(event_id)
                for answer in self.answers if answer.status != TAKEN_STATUS
                for event_id in answer.event_ids if event_id is not None}  # fmt: skip
        kept = {event_id: states for event_id, states in kept.items() if states}
        return "the inbox kept events of a refused request: %r" % kept if kept else None

    # -- the server's log -----------------------------------------------------------------

    def _says_secret_not_set(self, line):
        try:
            record = json.loads(line)
        except ValueError:
            return False
        if not isinstance(record, dict) or record.get("logger") != WEBHOOKS_LOGGER:
            return False
        message = str(record.get("message", "")).lower()
        return SECRET_WORD in message and any(words in message for words in NOT_SET_WORDS)

    def logged_secret_not_set(self):
        """Why the server's log has no line of the webhooks saying the secret is not set, within LOG_SETTLES_S."""
        deadline = time.monotonic() + LOG_SETTLES_S
        while True:
            lines = self.server_log.lines()
            if any(self._says_secret_not_set(line) for line in lines):
                return None
            if time.monotonic() > deadline:
                ours = [line for line in lines if WEBHOOKS_LOGGER in line]
                return "no line of %s says the secret is not set; its lines: %r; the log ends:\n%s" % (
                    WEBHOOKS_LOGGER, ours[-10:], "\n".join(lines[-20:]))  # fmt: skip
            time.sleep(POLL_S)
