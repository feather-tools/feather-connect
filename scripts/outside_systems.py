"""A shop and a warehouse outside the hub, for the crash tests and the durability run (fault-tests, design decision 2).

The hub's source and destination as one small web server a test owns, so nothing that is killed holds
the truth. The shop has orders, each change of one with the shop's own next number (`version`). It
gives them as a list in pages, by key, and as what changed after a number. The warehouse takes writes
for any number of routes by name. It notes each request in the order it arrived and, apart from that,
each change that took effect: so "sent again" and "took effect twice" are different numbers, and only the
second is a double. A route recognises a repeat in the way the test asks for (`Way`), or not at all, which
shows that a test would notice a double.

A test can make any kind of request wait, before it is acted on or once it was, before its answer (`hold`):
a kill then comes at a named moment, never after a sleep. A held request is let go (`let_go`), or dropped,
as one that never arrived (`drop`).

It uses the standard library alone, so the acceptance suite, the inner tests and `scripts/durability_run.py`
share it.
"""

import json
import sys
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Literal, cast
from urllib.parse import parse_qs, urlsplit

type Order = dict[str, Any]
type Kind = Literal["list", "fetch", "changes", "write", "find", "current", "reverse"]
type Moment = Literal["before", "after"]  # before the request is acted on, or after, before its answer
# How a route recognises a repeat: it writes the same values by key, under the idempotency key it saw before (the same
# values sent anew take effect again, as an appending system would show); it keeps idempotency keys; it refuses a second
# record of our id; it can only be searched first, by our id; or it recognises nothing, and every write takes effect.
type Way = Literal["key", "idempotency_key", "our_id", "search", "nothing"]

WAIT_S = 30.0  # the longest a test waits for a request to come, and a held request for the test
PAGE = 5_000  # how many orders a page gives when the question names no `limit`


class NotSeenError(AssertionError):
    """What a test waited for never came."""


@dataclass(frozen=True)
class Request:
    """One request as it arrived: its number, what it asked, of which route (empty for the shop's), and the keys it named."""

    number: int
    kind: Kind
    route: str
    keys: tuple[str, ...]
    at: float


@dataclass(frozen=True)
class Effect:
    """One change that took effect in the warehouse: the route, the order's key, the operation, the shop's number, and when."""

    route: str
    key: str
    op: str
    version: int | None  # None for a delete, which carries no record
    request: int  # the number of the request that made it
    at: float
    removed: int | None = None  # for a delete, the shop's number for the order's removal, when the shop removed it


@dataclass
class _Hold:
    """A hold on one kind of request: at which moment, which of its kind, and what became of those that wait."""

    moment: Moment
    skip: int  # this many of the kind go by first
    most: int | None  # and once this many wait, every later one goes by; None holds them all
    waiting: int = 0
    ended: Literal["let go", "dropped"] | None = None


@dataclass
class _Route:
    """What the warehouse keeps of one route: how it recognises a repeat, its records, and what it remembers."""

    way: Way = "key"
    records: dict[str, Order] = field(default_factory=dict[str, Order])  # by our id of the piece
    posted: set[str] = field(default_factory=set[str])  # the ids and idempotency keys it took
    unseen: set[str] = field(default_factory=set[str])  # ids it took that a search does not show yet
    refused: set[str] = field(default_factory=set[str])  # the keys of the orders it takes no change of
    shows_late: bool = False


class OutsideSystems:
    """The shop and the warehouse, serving on a port of 127.0.0.1 while `running`; every method may be called from any thread."""

    def __init__(self, port: int = 0, *, page_delay_s: float = 0.0) -> None:
        self._changed = threading.Condition()  # guards everything below
        self._orders: dict[str, Order] = {}
        self._version = 0
        self._removed: dict[str, int] = {}  # each order the shop removed: the number of its removal, after its changes'
        self._requests: list[Request] = []
        self._effects: list[Effect] = []
        self._routes: defaultdict[str, _Route] = defaultdict(_Route)
        self._holds: dict[Kind, _Hold] = {}
        self._page_delay_s = page_delay_s
        self._server = _Server(port, self._answer)

    @property
    def url(self) -> str:
        """The address both systems serve on."""
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    @contextmanager
    def running(self) -> Generator[OutsideSystems]:
        """Serves while the block runs; every request still held is dropped at its end."""
        thread = threading.Thread(target=self._server.serve_forever, args=(0.05,), name="outside-systems", daemon=True)
        thread.start()
        try:
            yield self
        finally:
            self.drop()
            self._server.shutdown()
            self._server.server_close()
            thread.join()

    # -- the shop -------------------------------------------------------------------------------------

    def change(self, *orders: Mapping[str, object]) -> list[Order]:
        """The shop makes or changes these orders, each by its `id`, giving each its next number; gives them as they are now."""
        with self._changed:
            made: list[Order] = []
            for each in orders:
                self._version += 1
                made.append({**each, "version": self._version})
            self._orders.update({str(each["id"]): each for each in made})
            return made

    def remove(self, *keys: object) -> None:
        """The shop deletes these orders."""
        with self._changed:
            for key in keys:
                del self._orders[str(key)]
                self._version += 1
                self._removed[str(key)] = self._version

    def orders(self) -> dict[str, Order]:
        """What the shop holds now, by key."""
        with self._changed:
            return dict(self._orders)

    # -- the warehouse --------------------------------------------------------------------------------

    def recognises(self, route: str, way: Way, *, shows_late: bool = False) -> None:
        """The route recognises a repeat this way; with `shows_late` a search misses what it took until `show`."""
        with self._changed:
            self._routes[route].way = way
            self._routes[route].shows_late = shows_late

    def refuse(self, route: str, *keys: object) -> None:
        """The route takes no change of these orders from now on; of none, it takes any again."""
        with self._changed:
            self._routes[route].refused = {str(key) for key in keys}

    def show(self, route: str) -> None:
        """A search of the route finds all it took from now on."""
        with self._changed:
            self._routes[route].unseen.clear()
            self._routes[route].shows_late = False

    def records(self, route: str) -> dict[str, Order]:
        """What the route's records are now, by the order's key."""
        with self._changed:
            return {str(each["id"]): each for each in self._routes[route].records.values()}

    def effects(self, route: str | None = None, key: object = None) -> list[Effect]:
        """Every change that took effect, in order; only the route's, or the key's, when named."""
        with self._changed:
            return [
                each
                for each in self._effects
                if (route is None or each.route == route) and (key is None or each.key == str(key))
            ]

    def requests(self, kind: Kind | None = None, route: str | None = None) -> list[Request]:
        """Every request that arrived, in order; only those of the kind or the route, when named."""
        with self._changed:
            return [
                each
                for each in self._requests
                if (kind is None or each.kind == kind) and (route is None or each.route == route)
            ]

    # -- holding --------------------------------------------------------------------------------------

    def hold(self, kind: Kind, moment: Moment = "before", *, skip: int = 0, most: int | None = None) -> None:
        """Requests of this kind wait from now on, `most` of them, once `skip` more have gone by, until `let_go` or `drop`."""
        with self._changed:
            self._holds[kind] = _Hold(moment, skip, most)

    def wait_held(self, kind: Kind, count: int = 1, timeout_s: float = WAIT_S) -> None:
        """Waits until `count` requests of the kind wait."""
        with self._changed:
            hold = self._holds[kind]
            if not self._changed.wait_for(lambda: hold.waiting >= count, timeout_s):
                raise NotSeenError(f"no {kind} request came within {timeout_s:.0f} s ({hold.waiting} of {count})")

    def let_go(self, kind: Kind) -> None:
        """What waits of the kind goes on, whether or not its sender still lives, and nothing of it waits any more."""
        self._end_hold(kind, "let go")

    def drop(self, kind: Kind | None = None) -> None:
        """What waits of the kind (of every kind when none is named) is dropped, never acted on if it wasn't yet."""
        with self._changed:
            kinds: list[Kind] = list(self._holds) if kind is None else [kind]
        for each in kinds:
            self._end_hold(each, "dropped")

    def _end_hold(self, kind: Kind, ended: Literal["let go", "dropped"]) -> None:
        with self._changed:
            self._holds.pop(kind).ended = ended
            self._changed.notify_all()

    def wait_for(self, condition: Callable[[], bool], what: str, timeout_s: float = WAIT_S) -> None:
        """Waits until `condition`, asked after each request and twice a second, holds; `what` names it when it never does."""
        deadline = time.monotonic() + timeout_s
        while not condition():
            left = deadline - time.monotonic()
            if left <= 0:
                raise NotSeenError(f"waited {timeout_s:.0f} s for {what}")
            with self._changed:
                self._changed.wait(min(left, 0.5))

    def _held(self, kind: Kind, moment: Moment) -> bool:
        """Waits while the kind is held at this moment; whether the request was dropped meanwhile."""
        with self._changed:
            hold = self._holds.get(kind)
            if hold is None or hold.moment != moment or hold.waiting == hold.most:
                return False
            if hold.skip > 0:
                hold.skip -= 1
                return False
            hold.waiting += 1
            self._changed.notify_all()
            self._changed.wait_for(lambda: hold.ended is not None, WAIT_S * 20)
            return hold.ended != "let go"

    # -- answering ------------------------------------------------------------------------------------

    def _answer(self, kind: Kind, route: str, asked: Mapping[str, Any]) -> object | None:
        """The answer to one request, noted first; None for one dropped, which gets no answer."""
        keys = tuple(asked["keys"]) if "keys" in asked else tuple(str(each["key"]) for each in asked.get("changes", ()))
        with self._changed:
            number = len(self._requests) + 1
            self._requests.append(Request(number, kind, route, keys, time.time()))
            self._changed.notify_all()
        if self._held(kind, "before"):
            return None
        if kind == "list" and self._page_delay_s:
            time.sleep(self._page_delay_s)
        with self._changed:
            answer = self._act(kind, route, asked, number)
            self._changed.notify_all()
        return None if self._held(kind, "after") else answer

    def _act(self, kind: Kind, route: str, asked: Mapping[str, Any], number: int) -> object:
        """What the shop or the warehouse does with one request; the lock is held."""
        match kind:
            case "list":
                return self._page(sorted(self._orders, key=int), asked, lambda key: int(key))
            case "changes":
                by_number = sorted(self._orders, key=lambda key: self._orders[key]["version"])
                return self._page(by_number, asked, lambda key: int(self._orders[key]["version"]))
            case "fetch":
                return [self._orders[key] for key in asked["keys"] if key in self._orders]
            case "find":
                return self._found(self._routes[route], str(asked["id"]))
            case "current":
                records = self._routes[route].records
                return {each: records.get(each) for each in asked["ids"]}
            case "write":
                return {each["change_id"]: self._write(route, each, number) for each in asked["changes"]}
            case _:  # "reverse"
                return {each["change_id"]: self._reverse(route, each, number) for each in asked["changes"]}

    def _page(self, keys: Sequence[str], asked: Mapping[str, Any], place: Callable[[str], int]) -> dict[str, object]:
        """The page of orders whose place is past `after`, `limit` of them at most, and whether it is the last."""
        after, limit = int(asked["after"]), int(asked.get("limit", PAGE))
        rest = [key for key in keys if place(key) > after]
        return {"orders": [self._orders[key] for key in rest[:limit]], "last": len(rest) <= limit}

    def _found(self, route: _Route, our_id: str) -> bool:
        """Whether a search of the route shows the piece of our id."""
        return our_id in route.posted and our_id not in route.unseen

    def _write(self, name: str, change: Mapping[str, Any], number: int) -> str:
        """Writes one change as the route recognises repeats; says "applied", "repeat" for one it had already, or "refused"."""
        route, our_id = self._routes[name], str(change["change_id"])
        if str(change["key"]) in route.refused:
            return "refused"
        if self._is_repeat(route, change):
            return "repeat"
        route.posted |= {our_id, str(change["idem_key"])}
        if route.shows_late:
            route.unseen.add(our_id)
        if change["op"] == "delete":
            route.records.pop(our_id, None)
        else:
            route.records[our_id] = change["record"]
        self._note(name, change, number)
        return "applied"

    def _is_repeat(self, route: _Route, change: Mapping[str, Any]) -> bool:
        """Whether the route knows the change as one it has, in its way."""
        our_id = str(change["change_id"])
        if change["op"] == "delete":  # it carries the record as it last was; one gone already shows in every way
            return our_id not in route.records and route.way != "nothing"
        match route.way:
            case "key":
                return route.records.get(our_id) == change["record"] and str(change["idem_key"]) in route.posted
            case "idempotency_key":
                return str(change["idem_key"]) in route.posted
            case "our_id":
                return our_id in route.posted
            case _:  # "search" or "nothing"
                return False

    def _reverse(self, name: str, change: Mapping[str, Any], number: int) -> str:
        """Takes the piece out again; "repeat" for one gone already."""
        if self._routes[name].records.pop(str(change["change_id"]), None) is None:
            return "repeat"
        self._note(name, {**change, "op": "reverse"}, number)
        return "applied"

    def _note(self, name: str, change: Mapping[str, Any], number: int) -> None:
        """Notes a change that took effect."""
        key, op = str(change["key"]), str(change["op"])
        record = cast(Order, change.get("record") or {}) if op == "upsert" else {}
        removed = self._removed.get(key) if op == "delete" else None
        self._effects.append(Effect(name, key, op, record.get("version"), number, time.time(), removed))


def doubled(effects: Iterable[Effect]) -> list[Effect]:
    """The changes that took effect twice: the same number of the same order in the same route, again."""
    seen: set[tuple[str, str, int]] = set()
    found: list[Effect] = []
    for each in effects:
        if each.version is None:
            continue
        change = (each.route, each.key, each.version)
        if change in seen:
            found.append(each)
        seen.add(change)
    return found


def backwards(effects: Iterable[Effect]) -> list[Effect]:
    """The changes that took effect after a newer one of the same order in the same route.

    A delete counts as the shop's removal: a change older than it that takes effect after it brings back what was removed.
    """
    newest: dict[tuple[str, str], int] = {}
    found: list[Effect] = []
    for each in effects:
        order = (each.route, each.key)
        if each.removed is not None:
            newest[order] = max(each.removed, newest.get(order, 0))
        if each.version is None:
            continue
        if each.version < newest.get(order, 0):
            found.append(each)
        newest[order] = max(each.version, newest.get(order, 0))
    return found


type _Answering = Callable[[Kind, str, Mapping[str, Any]], object | None]


class _Server(ThreadingHTTPServer):
    """The web server both systems answer on, each request on a thread of its own."""

    daemon_threads = True
    request_queue_size = 128

    def __init__(self, port: int, answering: _Answering) -> None:
        self.answering = answering
        super().__init__(("127.0.0.1", port), _Handler)

    def handle_error(self, request: Any, client_address: Any) -> None:
        """Says what went wrong, but for a sender killed while it waited for its answer: that is what the tests are for."""
        if not isinstance(sys.exception(), ConnectionError):
            super().handle_error(request, client_address)


class _Handler(BaseHTTPRequestHandler):
    """One request: `/shop/<kind>` or `/warehouse/<route>/<kind>`, its question in the address or, posted, as JSON."""

    def do_GET(self) -> None:
        """A question in the address."""
        asked = {name: values[0] for name, values in parse_qs(urlsplit(self.path).query).items()}
        self._reply(asked)

    def do_POST(self) -> None:
        """A question as JSON."""
        self._reply(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))

    def _reply(self, asked: Mapping[str, Any]) -> None:
        """Answers as JSON; a dropped request's connection is closed with no answer."""
        parts = urlsplit(self.path).path.strip("/").split("/")
        kind = cast(Kind, parts[-1])
        answer = cast(_Server, self.server).answering(kind, parts[1] if parts[0] == "warehouse" else "", asked)
        if answer is None:
            self.close_connection = True
            return
        body = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        """Keeps the test's output quiet."""
