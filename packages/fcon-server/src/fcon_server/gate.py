"""The gate (decision 1): ASGI middleware in front of every route, so pages are closed by default.

A route needs a signed-in user unless it is on the one short open list; a
forgotten entry makes a page too closed, which shows at once. An address that is
no route at all is closed too: only a signed-in user is told it is not found, so
a stranger can't tell which addresses exist. The exception is `/api/`, open here to
the API's own token check (`fcon_server.api.routes`), so an unknown `/api/` address
answers 404 to anyone; and `/hooks/`, open to the webhook receiver's own signature check
(`fcon_server.hooks`).

For every request it makes the context: the request's tenant (decision 2), a
request id, and `system:anonymous` until a session says who it is. For a closed
route it reads the `fcon_session` cookie, loads the session and its user (ending
one that has run out; a GET a page's own refresh sent, with `refreshed` in its query, is not use,
so it keeps no session from its idle sign-out), and puts them on the request as
`request.state.signed_in`; with no session it sends the visitor to sign-in,
naming the page asked for (`/sign-in?next=...`) when it was a GET.

A POST, PUT, PATCH or DELETE whose Origin names another site is refused before
anything else, signed in or not, except a webhook's under `/hooks/`, checked by its signature; one behind sign-in whose form token (the field
`csrf_token`, or the header `X-CSRF-Token`) is not the session's is refused too.
Both get the form-expired page (403) and a refused audit record (design point
5). A form is read whole for its token, but on a page that takes a file (`upload_paths`): there
the token is the form's first field, and only the start of the form is read, never the file
(publish-page-and-roles, decision 1). A form that may hold a file is refused everywhere else before
it is read. Any other form has a size limit, `LARGEST_FORM`, counted as it arrives; one over it gets
the form-too-large page (413).

A user who must choose a password is sent to that page from every other but
signing out.

A websocket is closed (1008) before any route: none is open by default.
"""

import asyncio
import contextlib
import hmac
import logging
from collections.abc import Callable
from email import message_from_bytes
from email.message import Message as Headed
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi import FastAPI
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.requests import HTTPConnection
from starlette.responses import RedirectResponse, Response
from starlette.status import WS_1008_POLICY_VIOLATION
from starlette.types import Message, Receive, Scope, Send
from starlette.websockets import WebSocketClose

from fcon_server.store.clock import Clock
from fcon_server.store.context import Context, bind
from fcon_server.store.errors import StoreError
from fcon_server.store.ids import NewId
from fcon_server.store.transaction import Store
from fcon_server.users.sessions import (
    FOREIGN_ORIGIN,
    FORM_TOO_LARGE,
    NO_FILE_TAKEN,
    REFRESHED_FIELD,
    WRONG_FORM_TOKEN,
    SignedIn,
    refuse_form,
    signed_in,
)
from fcon_server.users.tenant import request_tenant

logger = logging.getLogger("fcon.gate")

SESSION_COOKIE = "fcon_session"
ANONYMOUS = "system:anonymous"
CHANGES = frozenset({"POST", "PUT", "PATCH", "DELETE"})
FORM_TOKEN_FIELD = "csrf_token"  # noqa: S105 - a field name, not a secret
FORM_TOKEN_HEADER = "x-csrf-token"  # noqa: S105 - a header's name, not a secret
FORM = "application/x-www-form-urlencoded"
UPLOAD = "multipart/form-data"
# Bytes, as the API's bodies. The largest form a page sends, a hold's confirmation with 50 record
# keys, and a connection's secret such as a key file, have far less.
LARGEST_FORM = 1_000_000
THROWN_AWAY = 10_000_000  # how much more of a form over it is read and not kept, so that the browser shows why
LONGEST_FIRST_FIELD = 64_000  # bytes read of an upload to find its token, its first field
FIRST_FIELD_WITHIN_S = 60.0  # how long that field may take to arrive: no upload is waited for without end


def comes_from_another_site(headers: Headers) -> bool:
    """Whether the request's Origin is not this site's own (`null` included).

    A request without an Origin is left to the form token.
    """
    origin = headers.get("origin")
    return origin is not None and urlsplit(origin).netloc != headers.get("host", "")


def _is_own_refresh(scope: Scope) -> bool:
    """Whether the request is a page's own refresh: a GET with `refreshed` in its query, which is no one's use.

    Anyone can add the field, but it can only make a request count as no use, never keep a session open.
    """
    query = parse_qs(scope["query_string"].decode("latin-1"), keep_blank_values=True)
    return scope["method"] == "GET" and REFRESHED_FIELD in query


class FormTooLargeError(Exception):
    """A form of more than `LARGEST_FORM` bytes, of which nothing is kept."""


async def _throw_away(receive: Receive) -> None:
    """Reads what still arrives and keeps none of it: `THROWN_AWAY` bytes at most, for a minute at most."""
    arrived, more = 0, True
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(FIRST_FIELD_WITHIN_S):
            while more and arrived < THROWN_AWAY:
                message = await receive()
                arrived += len(message.get("body", b""))
                more = message.get("more_body", False)


async def read_body(receive: Receive) -> tuple[bytes, Receive]:
    """The whole body, and a `receive` that gives it to the app again; raises `FormTooLargeError`."""
    body, more = bytearray(), True
    while more:
        message = await receive()
        body += message.get("body", b"")
        more = message.get("more_body", False)
        if len(body) > LARGEST_FORM:
            if more:
                await _throw_away(receive)
            raise FormTooLargeError
    given = False

    async def again() -> Message:
        """Give the body already read on the first call, and what `receive` gives after that."""
        nonlocal given
        if given:
            return await receive()
        given = True
        return {"type": "http.request", "body": bytes(body), "more_body": False}

    return bytes(body), again


async def form_token(scope: Scope, receive: Receive) -> tuple[str, Receive]:
    """The token in the header `X-CSRF-Token`, else in the form's field; the form is read either way, for its size."""
    headers = Headers(scope=scope)
    body, receive = await read_body(receive)
    if (token := headers.get(FORM_TOKEN_HEADER)) is not None:
        return token, receive
    if not headers.get("content-type", "").startswith(FORM):
        return "", receive
    return parse_qs(body.decode("latin-1")).get(FORM_TOKEN_FIELD, [""])[0], receive


def _boundary(content_type: str) -> str:
    """The text between a multipart form's fields, as its content type gives it; "" for none."""
    headed = Headed()
    headed["content-type"] = content_type
    return headed.get_boundary("")


def _token_in(part: bytes) -> str:
    """The token in a form's first part, its headers and value; "" when it is another field."""
    headers, _, value = part.partition(b"\r\n\r\n")
    name = message_from_bytes(headers).get_param("name", header="content-disposition")
    return value.decode("latin-1") if name == FORM_TOKEN_FIELD else ""


async def first_field_token(content_type: str, receive: Receive) -> tuple[str, Receive]:
    """An upload's token, its first field, and a `receive` that gives the app the upload from its start.

    Reads only until that field is complete, at most about `LONGEST_FIRST_FIELD`, so no file is
    held in memory. The token is "" for a form that starts with anything else, or whose first field
    takes longer than `FIRST_FIELD_WITHIN_S`.
    """
    line = b"--" + _boundary(content_type).encode(errors="replace")
    read: list[Message] = []
    start, end, more = bytearray(), -1, True
    with contextlib.suppress(TimeoutError):  # no token was found then: the form is refused
        async with asyncio.timeout(FIRST_FIELD_WITHIN_S):
            while more and end < 0 and len(start) < LONGEST_FIRST_FIELD:
                read.append(await receive())
                start += read[-1].get("body", b"")
                more = read[-1].get("more_body", False)  # a visitor who went away sends none
                end = start.find(b"\r\n" + line, 0, LONGEST_FIRST_FIELD)

    async def again() -> Message:
        """The messages already read, one a call, then what `receive` gives."""
        return read.pop(0) if read else await receive()

    opening = line + b"\r\n"
    is_field = end >= 0 and len(line) > len(b"--") and start.startswith(opening)
    return _token_in(bytes(start[len(opening) : end])) if is_field else "", again


class Gate:
    """Lets a request through to the app only when the gate's rules allow it, and answers it otherwise.

    `open_paths` and `open_prefixes` need no sign-in; `signed_prefixes` are checked by their own
    signature and skip the Origin check; `while_choosing` are the
    paths a user who must choose a password may still open. `error_page` answers
    when the session cannot be read, and `form_expired_page` answers a refused
    form, `form_too_large_page` one over the size limit. `upload_paths` are the pages that take a file.
    """

    def __init__(  # noqa: PLR0913  # the site's pages and paths, by keyword; tests build a gate of their own
        self,
        app: FastAPI,
        *,
        store: Store,
        clock: Clock,
        new_id: NewId,
        open_paths: frozenset[str],
        open_prefixes: tuple[str, ...],
        sign_in_path: str,
        error_page: Callable[[], Response],
        form_expired_page: Callable[[], Response],
        form_too_large_page: Callable[[], Response],
        choose_password_path: str,
        while_choosing: frozenset[str],
        signed_prefixes: tuple[str, ...] = (),
        upload_paths: frozenset[str] = frozenset(),
    ) -> None:
        self.app = app
        self.store = store
        self.clock = clock
        self.new_id = new_id
        self.open_paths = open_paths
        self.open_prefixes = open_prefixes
        self.sign_in_path = sign_in_path
        self.error_page = error_page
        self.form_expired_page = form_expired_page
        self.form_too_large_page = form_too_large_page
        self.choose_password_path = choose_password_path
        self.while_choosing = while_choosing
        self.signed_prefixes = signed_prefixes
        self.upload_paths = upload_paths

    def _is_open(self, path: str) -> bool:
        """Whether `path` is open to anyone: on the open list, or under an open prefix."""
        return path in self.open_paths or path.startswith(self.open_prefixes)

    def _sign_in_address(self, scope: Scope) -> str:
        """Sign-in, naming the page a GET asked for, unless it was the overview."""
        asked = scope["path"] + (f"?{scope['query_string'].decode('latin-1')}" if scope["query_string"] else "")
        if scope["method"] != "GET" or asked == "/":
            return self.sign_in_path
        return f"{self.sign_in_path}?{urlencode({'next': asked})}"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Close a websocket, pass a lifespan event on, and let an http request through or answer it."""
        if scope["type"] == "websocket":  # none is open by default: a route needing one opens it here
            await WebSocketClose(WS_1008_POLICY_VIOLATION)(scope, receive, send)
            return
        if scope["type"] != "http":  # lifespan
            await self.app(scope, receive, send)
            return
        context = Context(tenant_id=request_tenant(), actor=ANONYMOUS, request_id=self.new_id().hex)
        state = scope.setdefault("state", {})
        state["context"] = context
        state["signed_in"] = None
        with bind(context):
            changes = scope["method"] in CHANGES
            if changes and (reason := self._refused_unread(scope)) is not None:
                await self._refuse(scope, receive, send, None, reason)
                return
            if self._is_open(scope["path"]):
                await self._answer_open(scope, receive, send)
                return
            session_id = HTTPConnection(scope).cookies.get(SESSION_COOKIE)
            try:
                found = await self._session(context, session_id, is_use=not _is_own_refresh(scope))
            except StoreError:
                logger.warning("a page could not read its session: the database did not answer")
                await self.error_page()(scope, receive, send)
                return
            if found is None:
                await RedirectResponse(self._sign_in_address(scope), status_code=303)(scope, receive, send)
                return
            state["context"] = found.caller.context
            state["signed_in"] = found
            with bind(found.caller.context):
                if changes:
                    refused, receive = await self._refused_form(scope, receive, found)
                    if refused is not None:
                        await self._refuse(scope, receive, send, found, refused)
                        return
                if found.must_choose_password and scope["path"] not in self.while_choosing:
                    await RedirectResponse(self.choose_password_path, status_code=303)(scope, receive, send)
                    return
                await self.app(scope, receive, send)

    async def _answer_open(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Lets a request for an open path through, a form for an open page (sign-in) only when it is not too large.

        What is under an open prefix, the API and the webhooks, limits the bodies it reads itself.
        """
        if scope["method"] in CHANGES and scope["path"] in self.open_paths:
            try:
                _, receive = await read_body(receive)
            except FormTooLargeError:
                await self._refuse(scope, receive, send, None, FORM_TOO_LARGE)
                return
        await self.app(scope, receive, send)

    async def _refused_form(self, scope: Scope, receive: Receive, found: SignedIn) -> tuple[str | None, Receive]:
        """Why a signed-in user's form is refused, or None, and a `receive` that gives the app the form."""
        try:
            token, receive = await self._form_token(scope, receive)
        except FormTooLargeError:
            return FORM_TOO_LARGE, receive
        is_theirs = hmac.compare_digest(token.encode(), found.form_token.encode())
        return None if is_theirs else WRONG_FORM_TOKEN, receive

    def _refused_unread(self, scope: Scope) -> str | None:
        """Why a change is refused before its body or its session is read, or None.

        A signed request (`signed_prefixes`, the webhooks) carries no cookie, so another site's
        Origin forges nothing: its signature is its check, and its receiver reads its body. `/api/`
        keeps both checks: a browser holding a token has no business calling it from another site.
        """
        if scope["path"].startswith(self.signed_prefixes):  # none given: never
            return None
        headers = Headers(scope=scope)
        if comes_from_another_site(headers):
            return FOREIGN_ORIGIN
        may_hold_a_file = UPLOAD in headers.get("content-type", "").lower()
        return NO_FILE_TAKEN if may_hold_a_file and scope["path"] not in self.upload_paths else None

    async def _form_token(self, scope: Scope, receive: Receive) -> tuple[str, Receive]:
        """The request's form token: from an upload's first field on a page that takes a file, else as `form_token` reads it."""
        headers = Headers(scope=scope)
        content_type = headers.get("content-type", "")
        is_upload = scope["path"] in self.upload_paths and content_type.lower().startswith(UPLOAD)
        if not is_upload:
            return await form_token(scope, receive)
        if (token := headers.get(FORM_TOKEN_HEADER)) is not None:
            return token, receive
        return await first_field_token(content_type, receive)

    async def _refuse(self, scope: Scope, receive: Receive, send: Send, found: SignedIn | None, reason: str) -> None:
        """The form-expired page (403), or the form-too-large one (413), with a refused audit record in the request's context."""
        context: Context = scope["state"]["context"]
        session_id = None if found is None else found.session_id
        try:
            await run_in_threadpool(refuse_form, self.store, context, session_id, reason)
        except StoreError:
            logger.warning("a refused form could not be audited: the database did not answer")
        page = self.form_too_large_page if reason == FORM_TOO_LARGE else self.form_expired_page
        await page()(scope, receive, send)

    async def _session(self, context: Context, session_id: str | None, *, is_use: bool) -> SignedIn | None:
        """The signed-in user of the session `session_id` names, or None without a live session."""
        if not session_id:
            return None
        return await run_in_threadpool(signed_in, self.store, self.clock, context, session_id, is_use=is_use)
