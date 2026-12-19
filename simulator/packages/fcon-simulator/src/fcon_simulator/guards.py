"""ASGI middleware that guards every answer of the simulator (design decisions 4 and 7, Threats).

`SafetyHeaders` adds the product's strict content policy and its companions to every answer, so
the page runs no inline script or style. `SameSiteOnly` refuses a change whose `Origin` names
another site, so a web page elsewhere cannot drive the simulator through a developer's browser.
`KnownHostsOnly` refuses a request whose `Host` is not one of the simulator's own names, so a web
page cannot reach it through a name of its own that resolves to this machine (DNS rebinding).
`BodyLimit` refuses a request body larger than `MAX_BODY_BYTES` with 413, whether its
`Content-Length` says so or it is streamed past the cap, so no call can fill the memory.
"""

from collections.abc import Collection
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# The product's content policy (ADR 0007), with connect-src for the page's refreshed parts (HTMX).
SAFETY_HEADERS = [
    (
        b"content-security-policy",
        (
            b"default-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self'; form-action 'self'; "
            b"frame-ancestors 'none'; base-uri 'none'"
        ),
    ),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"same-origin"),
]
READS = frozenset({"GET", "HEAD", "OPTIONS"})  # the methods that change nothing
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})  # this machine's names, always answered
MAX_BODY_BYTES = 1024 * 1024  # 1 MiB: a posted document of 1,000 items is about 200 KB


class SafetyHeaders:
    """Adds the safety headers to every answer."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Pass the request on, adding the safety headers when its answer starts."""

        async def send_with_headers(message: Message) -> None:
            """Send the message, with the headers added when it starts the answer."""
            if message["type"] == "http.response.start":
                message = {**message, "headers": [*message.get("headers", []), *SAFETY_HEADERS]}
            await send(message)

        await self.app(scope, receive, send_with_headers)


class SameSiteOnly:
    """Refuses a request that changes something when its `Origin` is another site than the simulator's."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Answer 403 to a change from another site; pass anything else on."""
        if scope["type"] == "http" and scope["method"] not in READS and _from_another_site(scope):
            refused = JSONResponse({"detail": "A change sent from another site is refused."}, status_code=403)
            await refused(scope, receive, send)
            return
        await self.app(scope, receive, send)


def _from_another_site(scope: Scope) -> bool:
    """Whether the request's `Origin` header names another host than the one it was sent to."""
    headers = Headers(scope=scope)
    origin = headers.get("origin")
    return origin is not None and urlsplit(origin).netloc != headers.get("host")


class KnownHostsOnly:
    """Refuses a request whose `Host` header names a host other than this machine and `hosts`."""

    def __init__(self, app: ASGIApp, hosts: Collection[str] = ()) -> None:
        self.app = app
        self.hosts = LOCAL_HOSTS | {name for name in map(host_name, hosts) if name}  # never the empty name

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Answer 400 to a request to another host; pass anything else on."""
        if scope["type"] == "http" and host_name(Headers(scope=scope).get("host", "")) not in self.hosts:
            refused = PlainTextResponse("The simulator answers only at its own host names.", status_code=400)
            await refused(scope, receive, send)
            return
        await self.app(scope, receive, send)


def host_name(host: str) -> str:
    """The name in a `Host` header or a setting, without its port or an IPv6 address's brackets, in lower case.

    A host with more than one ":" and no brackets is an IPv6 address given bare ("::1"), kept whole.
    """
    host = host.strip().lower()
    if host.startswith("["):
        return host[1:].partition("]")[0]
    if host.count(":") > 1:
        return host
    return host.partition(":")[0]


class BodyTooLargeError(Exception):
    """A request's body went past the cap while the app read it."""


class BodyLimit:
    """Refuses (413) a request whose body is larger than `limit` bytes, declared or streamed."""

    def __init__(self, app: ASGIApp, limit: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.limit = limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Answer 413 to a body over the cap: at once when declared, else as soon as it passes it."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        declared = Headers(scope=scope).get("content-length", "")
        if declared.isdigit() and int(declared) > self.limit:
            await self._too_large(scope, receive, send)
            return
        reading = _CappedBody(receive, self.limit)
        answer = _AnswerUnlessOver(send, reading)
        try:
            await self.app(scope, reading.receive, answer.send)
        except BodyTooLargeError:
            pass  # the app's answer to it was dropped; 413 is sent below
        if reading.over and not answer.started:
            await self._too_large(scope, receive, send)

    async def _too_large(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Send the 413 answer."""
        refused = JSONResponse({"detail": f"A request body may hold at most {self.limit} bytes."}, status_code=413)
        await refused(scope, receive, send)


class _CappedBody:
    """The request's body as the app reads it, counted; past the cap, every read raises BodyTooLargeError."""

    def __init__(self, receive: Receive, limit: int) -> None:
        self._receive = receive
        self._left = limit
        self.over = False

    async def receive(self) -> Message:
        """The next message of the request, unless the body has gone past the cap."""
        if self.over:
            raise BodyTooLargeError
        message = await self._receive()
        self._left -= len(message.get("body", b""))
        if self._left < 0:
            self.over = True
            raise BodyTooLargeError
        return message


class _AnswerUnlessOver:
    """The app's answer, passed on until the body has gone past the cap, then dropped."""

    def __init__(self, send: Send, reading: _CappedBody) -> None:
        self._send = send
        self._reading = reading
        self.started = False

    async def send(self, message: Message) -> None:
        """Pass `message` on, unless the body went past the cap before the answer started."""
        if self._reading.over and not self.started:
            return
        self.started = self.started or message["type"] == "http.response.start"
        await self._send(message)
