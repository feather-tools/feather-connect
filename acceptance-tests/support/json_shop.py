"""A shop with a JSON web API, standing in for the systems `fcon-connector-http` reads and writes
(openspec/changes/http-connector): a plain HTTP server of the scenario's own on 127.0.0.1 and a
free port, run on a thread like support/shop_api.py, closed when the scenario ends.

What it serves:

- `GET /orders`: its orders, as the list "orders" inside "data", or each under its number
  (`answers_by_number`); only those of the `status` asked for, only those changed since
  `updated_since`; 100 at a time once a way pages follow is named (`pages_by`, one of WAYS).
- `GET /orders/<id>`: one order as an object of its own, or "not found" (404).
- `PUT`, `POST`, `PATCH`, `DELETE` of an order, and `PUT` and `DELETE` of `/prices/<sku>`. An order
  created with `POST` gets an id of the shop's own ("S-1"), given back as "id", and answers to that
  id, never to the number posted ("number" on it from then on). The shop never makes a second one for
  an `Idempotency-Key` it has seen, which it answers as the first time, nor for an `external_id` it
  holds, which it refuses as a conflict (409); without either, the same order posted twice is there
  twice. It refuses a key it has seen sent with another order, as real APIs do.
- `GET /orders?number=<number>` searches for the order posted under a number: a list, empty when
  there is none. `/orders/ref:<external id>` is the order sent with that external id.

It signs a program in as `takes` says: not at all, by a key in a header, by a user and password
(HTTP Basic), or by an access token its token address gave (support/token_address.py). A call that
isn't signed in so is answered 401.

Its faults, each set by a scenario: a broken page, a cursor that never moves on, the orders sent on
to another address, one order that can't be read, an answer that is lost, a busy first call, prices
refused (with the key it was sent, when told to), and a base address that answers a given status.

It keeps every call with its headers in memory only, for the steps to ask what a side sent; it never
logs one.
"""

import base64
import itertools
import json
import threading
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

ORDERS_PATH, PRICES_PATH = "/orders", "/prices"
MAX_BODY_BYTES = 64 * 1024  # an order or a price is a small JSON object

# How an order reads.
ID, TOTAL, STATUS, UPDATED_AT = "id", "total", "status", "updated_at"
PAID, WAITING_FOR_PAYMENT, ARCHIVED = "paid", "waiting", "archived"
SKU, PRICE = "sku", "price"
NUMBER = "number"  # the order's number as the hub knows it, on an order the shop gave an id of its own
NUMBER_PARAM = "number"  # searches the orders for the one of that number

# How pages follow, and the parameters and places that say so.
PAGE_SIZE = 100
BY_PAGE, BY_OFFSET, BY_CURSOR, BY_LINK, BY_LAST = "page", "offset", "cursor", "link", "last"
WAYS = (BY_PAGE, BY_OFFSET, BY_CURSOR, BY_LINK, BY_LAST)
PAGE_PARAM, OFFSET_PARAM, LIMIT_PARAM, CURSOR_PARAM, AFTER_PARAM = "page", "offset", "limit", "cursor", "after"
NEXT_CURSOR, MORE = "next_cursor", "more"  # where an answer says there is more: the cursor, or a plain yes or no
STUCK_CURSOR = "c-stuck"

# What a call sends.
CHANGED_PARAM, STATUS_PARAM = "updated_since", "status"
REFERENCE = "ref:"
BY_REFERENCE = ORDERS_PATH + "/" + REFERENCE  # an order by the external id it was sent with
IDEMPOTENCY_KEY, EXTERNAL_ID = "idempotency-key", "external_id"  # a header (names in lower case), a field

BUSY_STATUS, BROKEN_STATUS, REFUSED_STATUS, CONFLICT_STATUS = 503, 500, 422, 409


@dataclass(frozen=True)
class SignIn:
    """How the shop signs a program in: `header` must hold one of `values()`; no header, no sign-in."""

    header: str | None = None
    values: object = field(default=tuple, repr=False)  # a function giving the header's accepted values now

    def takes(self, headers):
        """Whether a call with those headers (names in lower case) is signed in."""
        return self.header is None or headers.get(self.header.lower()) in self.values()


def no_sign_in():
    """The shop is open to anyone."""
    return SignIn()


def by_key(header, key):
    """The shop takes `key` in `header`."""
    return SignIn(header, lambda: [key])


def basic(user, password):
    """What HTTP Basic sends for a user and password: "Basic ZmVh..."."""
    return "Basic " + base64.b64encode(("%s:%s" % (user, password)).encode("utf-8")).decode("ascii")


def by_password(user, password):
    """The shop takes a user and password, as HTTP Basic sends them."""
    return SignIn("Authorization", lambda: [basic(user, password)])


def by_token(tokens):
    """The shop takes any access token the token address `tokens` gave."""
    return SignIn("Authorization", lambda: ["Bearer " + token for token in tokens.access_tokens_given()])


@dataclass(frozen=True)
class Call:
    """One call the shop got: its method, path, parameters, headers (names in lower case), body and answer's status."""

    method: str
    path: str
    params: dict
    headers: dict = field(repr=False)  # may hold a key: never shown
    body: object = field(repr=False, default=None)
    status: int | None = None

    def __repr__(self):
        return "%s %s %r -> %s" % (self.method, self.path, self.params, self.status)


@dataclass(frozen=True)
class Answer:
    """What the shop answers: a status, a JSON value (None for no body) and headers; `lost` when it never arrives."""

    status: int
    value: object = None
    headers: dict = field(default_factory=dict)
    lost: bool = False


def order(number, total=50, status=PAID, updated_at="2026-12-21T09:00:00+00:00"):
    """An order as the shop answers it."""
    return {ID: number, TOTAL: total, STATUS: status, UPDATED_AT: updated_at}


class JsonShop:
    """The scenario's shop: started on first use, answering as the scenario set it to, keeping each call."""

    def __init__(self):
        self.sign_in = no_sign_in()
        self.orders = {}  # number -> the order
        self.prices = {}  # sku -> its price, a Decimal
        self.by_number = False  # the orders answered each under its number, not in a list
        self.way = None  # how pages follow; None: every order in one answer
        self.broken_page = None  # the number of the page answered with an error, however often it is asked
        self.stuck = False  # every page answered with the same cursor
        self.orders_moved_to = None  # the address the orders' call is sent on to
        self.unreadable = set()  # the numbers of the orders whose own page answers with an error
        self.unlisted = set()  # the numbers of the orders the list leaves out, which their own page still answers
        self.loses_next_answer = False  # the next write is done and its answer never arrives
        self.busy_calls = 0  # how many of the next price calls are answered "busy"
        self.refuses_price = None  # a function (price, headers) -> why it is refused, or None
        self.base_answers = 200  # what the base address itself answers
        self._created = {}  # idempotency key -> the shop's own id of the order it created, and what was posted
        self._own_ids = itertools.count(1)
        self._calls = []
        self._lock = threading.Lock()
        self._server = None

    # -- what a scenario sets ---------------------------------------------------------------

    def holds_orders(self, *orders):
        """The shop holds these orders, each replacing the one with its number."""
        with self._lock:
            self.orders.update({each[ID]: each for each in orders})

    def pages_by(self, way):
        """From now on it gives PAGE_SIZE orders at a time, the next page found by `way` (one of WAYS)."""
        if way not in WAYS:
            raise ValueError("no way %r: one of %s" % (way, ", ".join(WAYS)))
        self.way = way

    # -- where it answers ---------------------------------------------------------------------

    def address(self):
        """Its base address (`http://127.0.0.1:<port>`); starts it if needed."""
        if self._server is None:
            self._start()
        return "http://127.0.0.1:%d" % self._server.server_address[1]

    # -- what it got --------------------------------------------------------------------------

    def calls(self, method=None, under=""):
        """Every call it got so far (of that method, whose path starts with `under`), oldest first."""
        with self._lock:
            return [call for call in self._calls if method in (None, call.method) and call.path.startswith(under)]

    def list_calls(self):
        """The calls for its list of orders, oldest first."""
        return [call for call in self.calls("GET") if call.path == ORDERS_PATH]

    def calls_holding(self, value):
        """The calls one of whose headers, parameters or body held `value`."""
        return [call for call in self.calls()
                if value in json.dumps([call.path, call.params, call.headers, call.body], default=str)]  # fmt: skip

    def orders_numbered(self, number):
        """The orders it holds for the order the hub knows as `number`, whichever id each has here."""
        with self._lock:
            return [each for each in self.orders.values() if str(each.get(NUMBER, each[ID])) == str(number)]

    # -- answering: reads ---------------------------------------------------------------------

    def _list(self, params):
        """The answer to a call for the orders: filtered, then whole or one page of them."""
        if self.orders_moved_to is not None:
            return Answer(302, headers={"Location": self.orders_moved_to + ORDERS_PATH})
        unlisted = {str(number) for number in self.unlisted}
        listed = [each for each in self.orders.values() if str(each[ID]) not in unlisted]
        found = sorted(listed, key=lambda each: str(each[ID]))
        if STATUS_PARAM in params:
            found = [each for each in found if each[STATUS] == params[STATUS_PARAM]]
        if NUMBER_PARAM in params:
            found = [each for each in found if str(each.get(NUMBER, each[ID])) == params[NUMBER_PARAM]]
        if CHANGED_PARAM in params:
            since = datetime.fromisoformat(params[CHANGED_PARAM])
            found = [each for each in found if datetime.fromisoformat(each[UPDATED_AT]) >= since]
        if self.by_number:
            return Answer(200, {"orders": {str(each[ID]): each for each in found}})
        if self.way is None:
            return Answer(200, {"data": {"orders": found}})
        return self._page(found, params)

    def _start_of_page(self, found, params):
        """Where in `found` the page asked for starts, by the way pages follow."""
        if self.way == BY_OFFSET:
            return int(params.get(OFFSET_PARAM, 0))
        if self.way == BY_CURSOR:
            cursor = params.get(CURSOR_PARAM, "c-0")
            return 0 if cursor == STUCK_CURSOR else int(cursor.removeprefix("c-"))
        if self.way == BY_LAST:
            numbers = [str(each[ID]) for each in found]
            return numbers.index(params[AFTER_PARAM]) + 1 if AFTER_PARAM in params else 0
        return (int(params.get(PAGE_PARAM, 1)) - 1) * PAGE_SIZE  # BY_PAGE and BY_LINK

    def _page(self, found, params):
        """One page of the orders, and how it says there is another."""
        start = self._start_of_page(found, params)
        end = start + PAGE_SIZE
        if self.broken_page is not None and start == (self.broken_page - 1) * PAGE_SIZE:
            return Answer(BROKEN_STATUS, {"message": "the shop's page is broken"})
        value, headers, more = {"data": {"orders": found[start:end]}}, {}, end < len(found)
        if self.way == BY_CURSOR:
            value[NEXT_CURSOR] = STUCK_CURSOR if self.stuck else "c-%d" % end if more else None
        if self.way == BY_LAST:
            value[MORE] = more
        if self.way == BY_LINK and more:
            following = {**params, PAGE_PARAM: end // PAGE_SIZE + 1}
            headers["Link"] = '<%s%s?%s>; rel="next"' % (self.address(), ORDERS_PATH, urlencode(following))
        return Answer(200, value, headers)

    def _one(self, key):
        """The answer to a call for one order, by its id here."""
        if key in {str(number) for number in self.unreadable}:
            return Answer(BROKEN_STATUS, {"message": "the shop can't read the order"})
        found = self._held(key)
        return Answer(200, found) if found else Answer(404, {"message": "no such order"})

    def _held(self, key):
        """The order whose id here is `key`, or None: an order the shop created has an id of its own, not our number,
        and is found by its external id only when the path says it is one ("ref:1003")."""
        if key.startswith(REFERENCE):
            external = key.removeprefix(REFERENCE)
            return next((each for each in self.orders.values() if str(each.get(EXTERNAL_ID)) == external), None)
        return next((each for each in self.orders.values() if str(each[ID]) == key), None)

    # -- answering: writes --------------------------------------------------------------------

    def _create(self, headers, body):
        """An order posted: a new one, with an id of the shop's own, unless its key or external id is known."""
        key, external = headers.get(IDEMPOTENCY_KEY), body.get(EXTERNAL_ID)
        known, posted = self._created.get(key, (None, body)) if key else (None, body)
        if posted != body:
            return Answer(REFUSED_STATUS, {"message": "this idempotency key was sent with another order"})
        if external is not None and any(each.get(EXTERNAL_ID) == external for each in self.orders.values()):
            return Answer(CONFLICT_STATUS, {"message": "an order with this external id is here already"})
        if known is not None:
            return Answer(200, self.orders[known])
        own_id = "S-%d" % next(self._own_ids)
        self.orders[own_id] = {**body, ID: own_id, NUMBER: body.get(ID)}
        if key:
            self._created[key] = (own_id, body)
        return Answer(201, self.orders[own_id])

    def _change_order(self, method, key, body):
        """An order set by its id, changed, or deleted."""
        held = self._held(key)
        if method == "PUT":
            kept = {**body, ID: held[ID] if held else body.get(ID, key)}
            self.orders[kept[ID]] = kept
            return Answer(200, kept)
        if held is None:
            return Answer(404, {"message": "no such order"})
        if method == "DELETE":
            del self.orders[held[ID]]
            return Answer(204)
        self.orders[held[ID]] = {**held, **body, ID: held[ID], NUMBER: held.get(NUMBER, held[ID])}
        return Answer(200, self.orders[held[ID]])

    def _change_price(self, method, sku, headers, body):
        """A price set or deleted by its sku, unless the shop is busy or refuses it."""
        if self.busy_calls:
            self.busy_calls -= 1
            return Answer(BUSY_STATUS, {"message": "the shop is busy"}, {"Retry-After": "1"})
        if method == "DELETE":
            return Answer(204 if self.prices.pop(sku, None) is not None else 404)
        if not isinstance(body.get(PRICE), int | Decimal):
            return Answer(REFUSED_STATUS, {"message": "price must be a number"})
        price = Decimal(body[PRICE])
        why = self.refuses_price(price, headers) if self.refuses_price else None
        if why:
            return Answer(REFUSED_STATUS, {"message": why})
        self.prices[sku] = price
        return Answer(200, {SKU: sku, PRICE: str(price)})

    def _write(self, method, path, headers, body):
        """The answer to a write, done now; lost when the scenario said the next one is."""
        kind, _, key = path.strip("/").partition("/")
        if kind == PRICES_PATH.strip("/") and key and method in ("PUT", "DELETE"):
            return self._change_price(method, unquote(key), headers, body)
        if kind != ORDERS_PATH.strip("/"):
            return Answer(404, {"message": "no such path"})
        answer = self._create(headers, body) if method == "POST" else self._change_order(method, unquote(key), body)
        lost, self.loses_next_answer = self.loses_next_answer, False
        return Answer(answer.status, answer.value, lost=lost)

    def _answer(self, method, path, params, headers, body):  # noqa: PLR0913 - a call's parts
        """What the shop answers a call with."""
        if not self.sign_in.takes(headers):
            return Answer(401, {"message": "not signed in"})
        if method != "GET":
            return self._write(method, path, headers, body)
        if path == ORDERS_PATH:
            return self._list(params)
        if path.startswith(ORDERS_PATH + "/"):
            return self._one(unquote(path.removeprefix(ORDERS_PATH + "/")))
        if path in ("", "/"):
            return Answer(self.base_answers, {"message": "the shop"})
        return Answer(404, {"message": "no such path"})

    def _take(self, method, target, headers, body):
        """Answers a call, one at a time, and keeps it."""
        split = urlsplit(target)
        params = dict(parse_qsl(split.query, keep_blank_values=True))
        with self._lock:
            answer = self._answer(method, split.path, params, headers, body)
            self._calls.append(Call(method, split.path, params, headers, body, answer.status))
        return answer

    # -- the server ---------------------------------------------------------------------------

    def _start(self):
        """Starts the server on a free port of 127.0.0.1, on a thread of its own."""
        shop = self

        class Handler(BaseHTTPRequestHandler):
            """Hands every call of any method to the shop and sends its answer, or none when it is lost."""

            def _handle(self):
                length = min(int(self.headers.get("Content-Length") or 0), MAX_BODY_BYTES)
                raw = self.rfile.read(length) if length else b""
                headers = {name.lower(): value for name, value in self.headers.items()}
                answer = shop._take(self.command, self.path, headers, json.loads(raw, parse_float=Decimal) if raw else {})
                if answer.lost:
                    self.close_connection = True  # the write is done; the caller never hears of it
                    return
                self._send(answer)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _handle

            def _send(self, answer):
                body = b"" if answer.value is None else json.dumps(answer.value, default=str).encode("utf-8")
                self.send_response(answer.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                for name, value in answer.headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                """Says nothing: the steps report what it got."""

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)  # a free port, chosen by the system
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, name="json-shop", daemon=True).start()

    def close(self):
        """Stops the server, if it was started."""
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
