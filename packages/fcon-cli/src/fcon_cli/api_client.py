"""Calling a server's JSON API from the command line (server-commands, design decisions 2 and 4; ADR 0032).

The standard library's `urllib`, the environment's token as `Authorization: Bearer`, and no
redirect followed: a redirect would carry the token to another address, so it is refused. A call
to this machine goes through no proxy. The wait is limited per socket operation: connecting, and
each read of the answer, waits at most `WAIT_S` seconds, so a slow trickle can take longer. An
answer over `LARGEST_ANSWER` bytes is not the API's. Control characters are dropped from the
answer's texts, so a server's words cannot steer the terminal they are printed on. Every way a
call fails (a token refused, a refusal of the server, an answer not of the API's form, a server out of reach or silent) is a
`UsedWronglyError`: a finding a person can act on, never a traceback. The token is never in a
finding, nor is an exception's text, which could quote it. `put_file` sends a file as the body
(`fcon publish`; package-registry, design decision 3), read from disk as it goes; a server that
answers before reading it all, to refuse it, stops the sending, and its answer is read and said.
"""

import http.client
import json
import os
import re
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import IO, Any, BinaryIO, cast
from urllib.parse import urlsplit

from fcon_cli.environments import THIS_MACHINE, Environment
from fcon_cli.project.findings import UsedWronglyError

WAIT_S = 60.0  # seconds: the longest a command waits on the server, for each read (design decision 4)
CONTROL = re.compile("[\x00-\x09\x0b-\x1f\x7f-\x9f]")  # C0, DEL and C1, which a terminal obeys; a newline stays
LARGEST_ANSWER = 5_000_000  # bytes: an answer longer is not the API's, and is not read on


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Follows no redirect: the answer stays the 3xx it was, so the token goes nowhere else."""

    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        """No new request for a redirect."""
        return


class _Uploading(http.client.HTTPConnection):
    """A connection that stops sending, without failing, once the server has stopped reading.

    A server refusing a file (too large, a token refused) answers and closes before reading it
    all; the rest of the file is then not sent, and the answer, read next, says why.
    """

    has_stopped = False

    def send(self, data: Any) -> None:
        """Sends `data`, unless the server has stopped reading."""
        if self.has_stopped:
            return
        try:
            super().send(data)
        except BrokenPipeError, ConnectionResetError:
            self.has_stopped = True  # safe: the answer is read next, and a missing one is a finding


class _UploadingTls(_Uploading, http.client.HTTPSConnection):
    """`_Uploading` over https."""


class _UploadHandler(urllib.request.HTTPHandler):
    """Opens http addresses with `_Uploading`."""

    def http_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        """The answer to `req`, sent through `_Uploading`."""
        return self.do_open(_Uploading, req)


class _UploadTlsHandler(urllib.request.HTTPSHandler):
    """Opens https addresses with `_UploadingTls`, verified as every https call is."""

    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        """The answer to `req`, sent through `_UploadingTls`."""
        return self.do_open(_UploadingTls, req)


def _opener(environment: Environment, *, uploading: bool = False) -> urllib.request.OpenerDirector:
    """The opener of one call, made anew so it reads the proxy settings as they are now.

    A call to this machine goes through no proxy: it may be plain http, and a proxy would see the token.
    `uploading` sends through the connections that stop sending when the server stops reading.
    """
    handlers: list[urllib.request.BaseHandler] = [_NoRedirects()]
    if uploading:
        handlers += [_UploadHandler(), _UploadTlsHandler()]
    if urlsplit(environment.url).hostname in THIS_MACHINE:
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def _refused(environment: Environment, code: str, message: str, fix: str) -> UsedWronglyError:
    """A finding about a call to the environment."""
    return UsedWronglyError(code, f"environment {environment.name}", message, fix)


def unexpected_answer(environment: Environment, status: int | None = None) -> UsedWronglyError:
    """The finding for an answer not of the API's form; `status` is None when it was not even HTTP."""
    answered = "answered" if status is None else f"answered {status},"
    return _refused(
        environment,
        "unexpected-answer",
        f"{environment.name} {answered} not as Feather Connect's API does",
        f"Check that {environment.origin} is the address of a Feather Connect server of this version.",
    )


def _cannot_reach(environment: Environment) -> UsedWronglyError:
    """The finding for a server that cannot be called at its address."""
    return _refused(
        environment,
        "cannot-reach",
        f"cannot reach {environment.name} at {environment.origin}",
        "Check the address, and that the server is running.",
    )


def _body(answer: IO[bytes]) -> bytes | None:
    """The answer's body; None when it is over `LARGEST_ANSWER` bytes (no more is read) or cut short."""
    body = answer.read(LARGEST_ANSWER + 1)
    if len(body) > LARGEST_ANSWER:
        return None
    try:
        answer.read()  # nothing is left, unless the answer ended before the length it gave
    except http.client.IncompleteRead:
        return None
    return body


def _printable(text: object) -> object:
    """`text` without control characters when it is a text; any other value as it is."""
    return CONTROL.sub("", text) if isinstance(text, str) else text


def _clean(data: dict[str, object]) -> dict[str, object]:
    """`data` with control characters dropped from every text in it, keys too, at any depth.

    A stack, not recursion: an answer nested deeper than Python recurses is still cleaned.
    """
    pending: list[object] = [data]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            mapping = cast(dict[object, object], item)
            cleaned = {_printable(key): _printable(value) for key, value in mapping.items()}
            mapping.clear()
            mapping.update(cleaned)
            pending.extend(mapping.values())
        elif isinstance(item, list):
            listed = cast(list[object], item)
            listed[:] = [_printable(value) for value in listed]
            pending.extend(listed)
    return data


def _object(body: bytes | None) -> dict[str, object] | None:
    """The body as a JSON object, its texts cleaned; None when it is not one, or there is none."""
    if body is None:
        return None
    try:
        data: object = json.loads(body)
    except ValueError, RecursionError:  # RecursionError: nested deeper than the parser's stack
        return None
    return _clean(cast(dict[str, object], data)) if isinstance(data, dict) else None


def _refusal(environment: Environment, status: int, body: bytes | None) -> UsedWronglyError:
    """The finding for the server's refusal, answered `status` with `body`: a redirect, a token refused, or its own words."""
    if 300 <= status < 400:
        return _refused(
            environment,
            "redirect-refused",
            f"{environment.name} answered with a redirect, which is never followed, so the token goes nowhere else",
            f"Give the address the server answers at itself, such as {environment.origin} with https://.",
        )
    if status == 401:
        variable = f"FCON_ENV_{environment.name.upper().replace('-', '_')}_TOKEN"
        return _refused(
            environment,
            "token-not-valid",
            f"the token is not valid for {environment.name}",
            f"Ask an administrator of {environment.name} for a new token (fcon tokens add, on its server), "
            f"then set {variable}.",
        )
    error = (_object(body) or {}).get("error")
    if not isinstance(error, dict):
        return unexpected_answer(environment, status)
    said = cast(dict[str, object], error)
    return _refused(environment, str(said.get("code")), str(said.get("message")), str(said.get("fix")))


def _exchange(
    environment: Environment, request: urllib.request.Request, timeout_s: float, *, uploading: bool
) -> tuple[int, bytes | None]:
    """Sends `request` and reads the answer, a refusal's too: its status and body (`_body`).

    Raises what `urllib` and `http.client` raise, while sending or while reading; `_answer` turns each into a finding.
    """
    try:
        with _opener(environment, uploading=uploading).open(request, timeout=timeout_s) as answer:
            return answer.status, _body(answer)
    except urllib.error.HTTPError as err:  # an answer of 300 or more: its body is read, then closed
        with err:
            return err.code, _body(err)


def call(
    environment: Environment,
    method: str,
    path: str,
    body: dict[str, object] | None = None,
    *,
    timeout_s: float = WAIT_S,
) -> dict[str, object]:
    """The JSON object the environment's API answers `method path` with, sending `body` as JSON.

    Raises `UsedWronglyError` for every way the call fails.
    """
    request = urllib.request.Request(  # noqa: S310 - the address is checked: https, or http to this machine
        environment.url.rstrip("/") + path,
        data=None if body is None else json.dumps(body).encode(),
        method=method,
        headers={
            "Authorization": f"Bearer {environment.token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
    )
    return _answer(environment, request, timeout_s, uploading=False)


def put_file(
    environment: Environment, path: str, body: BinaryIO, headers: Mapping[str, str], *, timeout_s: float
) -> dict[str, object]:
    """The JSON object the environment's API answers `PUT path` with, the open file `body` sent as the body.

    The file is read as it is sent, never whole into memory, with its length declared and
    `headers` added. Raises `UsedWronglyError` for every way the call fails, as `call` does.
    """
    request = urllib.request.Request(  # noqa: S310 - the address is checked: https, or http to this machine
        environment.url.rstrip("/") + path,
        data=body,
        method="PUT",
        headers={
            **headers,
            "Authorization": f"Bearer {environment.token}",
            "Accept": "application/json",
            "Content-Type": "application/octet-stream",
            "Content-Length": str(os.fstat(body.fileno()).st_size),
        },
    )
    return _answer(environment, request, timeout_s, uploading=True)


def _answer(
    environment: Environment, request: urllib.request.Request, timeout_s: float, *, uploading: bool
) -> dict[str, object]:
    """The JSON object the environment answers `request` with; raises `UsedWronglyError` for every way it fails.

    `uploading` sends a file's body through `_opener`'s connections that stop when the server stops reading.
    """
    try:
        status, raw = _exchange(environment, request, timeout_s, uploading=uploading)
    except ValueError, http.client.InvalidURL:  # an address or header http.client refuses (a
        # UnicodeError for a bad host name among them); its text may quote the token, so none is said
        raise _cannot_reach(environment) from None
    except http.client.HTTPException:  # not HTTP, or cut short; its text may quote the answer
        raise unexpected_answer(environment) from None
    except OSError as err:  # a URLError, or the connection broken off (reset, TLS) while the answer is read
        if isinstance(err, TimeoutError) or (
            isinstance(err, urllib.error.URLError) and isinstance(err.reason, TimeoutError)
        ):
            raise _refused(
                environment,
                "no-answer",
                f"{environment.name} did not answer within {timeout_s:g} seconds",
                "Try again; if it keeps happening, ask whoever runs the server.",
            ) from None
        raise _cannot_reach(environment) from None
    if status >= 300:
        raise _refusal(environment, status, raw)
    found = _object(raw)
    if found is None:
        raise unexpected_answer(environment, status)
    return found
