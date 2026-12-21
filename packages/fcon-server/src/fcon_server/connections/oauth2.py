"""The worker's OAuth2 client: one call to a side's token address (oauth2-tokens design decision 3; issue 88, A2, A12, A13, B8, B9).

`get_token` posts the side's grant as a form to its token address, the client's details in a
basic header or in the form, and the scope when there is one. It calls only https, or plain http
when the development setting allows it (FCON_SIGN_IN_ALLOW_HTTP), follows no redirect, gives up
on any step that takes over `TIMEOUT_S`, stops reading the answer's body once the call has taken
`DEADLINE_S`, and reads at most `LARGEST_ANSWER` bytes. The deadline does not bound the steps
before the body (looking up the name, connecting, TLS, the headers), which urllib gives no handle
to stop, so a call can outlast the refresh lease; what it writes then is fenced instead: the token
service keeps its new refresh token only while the side still holds the one it was claimed with
(`tokens._write_answer`; A3, C2).
What came back is `Issued` (a token, its lifetime, a new refresh token if one came), `Refused`
(with a code from `FAILURES`: a recognised OAuth2 code, or one of the hub's own) or `Passing` (a
failure that may change on its own, with the wait the system asked for). Nothing else of the
system's answer is kept, and nothing here logs or raises a token, a secret or the system's words.
`failure_words` says each failure in the hub's own words.

The token service calls it, outside any transaction; the token code lives in the server, never in
the SDK, so a package's code cannot reach it (design decision 2).
"""

import base64
import http.client
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from email.message import Message
from typing import Any, Literal, Protocol, cast
from urllib.parse import quote_plus, urlencode, urlsplit

from fcon_sdk.kit import OAuth2

type KnownCode = Literal[
    "invalid_grant",
    "invalid_client",
    "invalid_scope",
    "unauthorized_client",
    "unsupported_grant_type",
    "invalid_request",
]
type RefusalCode = KnownCode | Literal["refused", "short_lived", "address"]
# The token service's own: a token turned down twice (`rejected`); a side whose sign-in isn't all set
# (`not_set`), or one of whose secrets was not saved for its addresses (`other_address`), found before any call.
type Failure = RefusalCode | Literal["rejected", "not_set", "other_address"]

TIMEOUT_S = 10.0  # each step of the call: connecting, sending, each read
DEADLINE_S = 20.0  # reading the answer's body, from the call's start, under the 30 s refresh lease (A3)
LARGEST_ANSWER = 64 * 1024  # bytes read of a token address's answer (A13)
SHORTEST_LIFETIME_S = 300  # a token lasting this long or less is refused (B9)
LONGEST_LIFETIME_S = 365 * 24 * 3600  # a longer lifetime is kept as a year, so a token's expiry stays a date
LONGEST_WAIT_S = 3600  # a longer wait a busy answer asks for is kept as an hour
# The OAuth2 error codes (RFC 6749 § 5.2) kept from a refusal; any other is "refused" (B8).
KNOWN_CODES: frozenset[str] = frozenset(
    {
        "invalid_grant",
        "invalid_client",
        "invalid_scope",
        "unauthorized_client",
        "unsupported_grant_type",
        "invalid_request",
    }
)
_PASSING = frozenset({408, 429})  # with 5xx, answers that may change on its own (A12)

# Each failure a side's sign-in records, in the hub's own words, never the system's.
_WORDS: dict[Failure, str] = {
    "invalid_grant": "the refresh token or grant is not accepted",
    "invalid_client": "the client is not accepted",
    "invalid_scope": "the scope is not accepted",
    "unauthorized_client": "the client may not use this grant",
    "unsupported_grant_type": "the system does not support this grant",
    "invalid_request": "the system found the sign-in request malformed",
    "refused": "the system refused the sign-in",
    "rejected": "the system turned down its new access token too",
    "short_lived": "the system's tokens last 5 minutes or less, which isn't supported",
    "address": "the token address must use https and answer without redirecting",
    "not_set": "the sign-in's settings and secrets aren't all set",
    "other_address": "the sign-in's secrets were not saved for its token and base addresses, so they must be set again",
}
FAILURES: tuple[Failure, ...] = tuple(_WORDS)


@dataclass(frozen=True)
class SignInValues:
    """What a side signs in with: its token address, its client's details, its refresh token and scope, when it has them."""

    token_url: str
    client_id: str
    client_secret: str = field(repr=False)
    refresh_token: str | None = field(default=None, repr=False)
    scope: str | None = None


@dataclass(frozen=True)
class Issued:
    """A token the system gave: the access token, its lifetime in seconds, and a new refresh token when one came."""

    access_token: str = field(repr=False)
    expires_in: int
    refresh_token: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Refused:
    """The system, or the hub, refused the sign-in, by `code`; a new refresh token that still came is kept (C8)."""

    code: RefusalCode
    refresh_token: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Passing:
    """The token address could not give a token now: a timeout, no answer, 408, 429 or 5xx; the wait it asked for, if any."""

    retry_after_s: int | None


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Follows no redirect: urllib then raises the 3xx answer as an `HTTPError`."""

    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:  # Any: the base class's arguments, none read
        """Gives no request to follow the redirect with."""
        return


_OPENER = urllib.request.build_opener(_NoRedirects)


def failure_words(code: Failure) -> str:
    """A failure of a side's sign-in in the hub's own words: "the client is not accepted"."""
    return _WORDS[code]


def _is_allowed(url: str, *, allow_http: bool) -> bool:
    """Whether the token address may be called: https with a host, or plain http when the development setting allows."""
    parts = urlsplit(url)
    return bool(parts.hostname) and (parts.scheme == "https" or (allow_http and parts.scheme == "http"))


def _request(sign_in: OAuth2, values: SignInValues) -> urllib.request.Request:
    """The token call: the grant as a form, the client's details in a basic header or in the form (RFC 6749 § 2.3.1, 4.4, 6)."""
    form = {"grant_type": sign_in.grant}
    if sign_in.grant == "refresh_token":
        if values.refresh_token is None:
            raise ValueError("the refresh-token grant needs the refresh token")
        form["refresh_token"] = values.refresh_token
    if values.scope:
        form["scope"] = values.scope
    headers = {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}
    if sign_in.client_auth == "basic":
        pair = f"{quote_plus(values.client_id, safe='')}:{quote_plus(values.client_secret, safe='')}"
        headers["Authorization"] = f"Basic {base64.b64encode(pair.encode()).decode()}"
    else:
        form |= {"client_id": values.client_id, "client_secret": values.client_secret}
    return urllib.request.Request(values.token_url, data=urlencode(form).encode(), headers=headers, method="POST")  # noqa: S310  # https, or http by the development setting, checked before


class _Answer(Protocol):
    """What the body is read from: urllib's answer or error answer, both reading as http.client's."""

    def read1(self, size: int = -1, /) -> bytes:
        """At most `size` bytes of the body, as soon as any have come; none once it has all been read."""
        ...


def _body(answer: _Answer, deadline: float) -> bytes:
    """An answer's body, at most `LARGEST_ANSWER` + 1 bytes; raises `TimeoutError` once the call's deadline has passed.

    Read as it comes, so a token address sending a byte at a time cannot hold the call past it.
    """
    body = b""
    while len(body) <= LARGEST_ANSWER:
        if time.monotonic() > deadline:
            raise TimeoutError
        piece = answer.read1(LARGEST_ANSWER + 1 - len(body))
        if not piece:
            break
        body += piece
    return body


def _json(body: bytes) -> dict[str, object]:
    """An answer's body as a JSON object; empty when it is too large, not JSON or not an object."""
    if len(body) > LARGEST_ANSWER:
        return {}
    try:
        found: object = json.loads(body)
    except ValueError:  # not UTF-8 or not JSON
        return {}
    return cast(dict[str, object], found) if isinstance(found, dict) else {}


def _seconds(said: str, longest_s: int) -> int | None:
    """Whole seconds written in ASCII digits, at most `longest_s`; None for anything else."""
    if not (said.isascii() and said.isdigit()):
        return None
    if len(said) > len(str(longest_s)):  # past the longest, and maybe too long for int() to read
        return longest_s
    return min(int(said), longest_s)


def _lifetime(given: object) -> int | None:
    """A token's lifetime in whole seconds, at most a year, from a JSON number or digits; None for anything else."""
    if isinstance(given, int) and not isinstance(given, bool):
        return min(given, LONGEST_LIFETIME_S)
    return _seconds(given, LONGEST_LIFETIME_S) if isinstance(given, str) else None


def _issued(body: bytes) -> Issued | Refused:
    """A token from a 2xx answer; refused when it gives no token and lifetime, or a token lasting 5 minutes or less.

    An empty access token is no token; an empty refresh token is none given (Codex review).
    """
    answer = _json(body)
    token, lifetime, refresh = (
        answer.get("access_token"),
        _lifetime(answer.get("expires_in")),
        answer.get("refresh_token"),
    )
    if not isinstance(token, str) or not token or lifetime is None or not isinstance(refresh, str | None):
        return Refused("refused")
    refresh = refresh or None
    if lifetime <= SHORTEST_LIFETIME_S:
        return Refused("short_lived", refresh_token=refresh)
    return Issued(token, lifetime, refresh)


def _retry_after(headers: Message) -> int | None:
    """The wait a `Retry-After` header asks for, at most an hour, when it gives whole seconds; None otherwise."""
    return _seconds((headers.get("Retry-After") or "").strip(), LONGEST_WAIT_S)


def _failed(err: urllib.error.HTTPError, deadline: float) -> Refused | Passing:
    """What an error answer means: a redirect, passing, a refusal with its code if recognised, or the system refusing.

    Raises `TimeoutError` when its body is still coming at the call's `deadline`.
    """
    status = err.code
    if status in _PASSING or status >= 500:
        return Passing(_retry_after(err.headers))
    if 300 <= status < 400:
        return Refused("address")
    body = _body(cast(_Answer, err), deadline) if status in (400, 401) else b""  # its answer's, which it reads through
    code = _json(body).get("error")
    return Refused(cast(KnownCode, code)) if isinstance(code, str) and code in KNOWN_CODES else Refused("refused")


def get_token(sign_in: OAuth2, values: SignInValues, *, allow_http: bool) -> Issued | Refused | Passing:
    """Asks the side's token address for a token with `values`, by the `sign_in` the package declares.

    `allow_http` is the development setting, FCON_SIGN_IN_ALLOW_HTTP. A token address it may not
    call is `Refused("address")`, before anything is sent. Raises `ValueError` for a
    refresh-token grant given no refresh token, which the caller checks first.
    """
    if not _is_allowed(values.token_url, allow_http=allow_http):
        return Refused("address")
    try:
        return _answered(_request(sign_in, values), time.monotonic() + DEADLINE_S)
    except OSError, http.client.HTTPException:  # no answer, a broken one (TLS too), or not in time: may come later
        return Passing(None)


def _answered(request: urllib.request.Request, deadline: float) -> Issued | Refused | Passing:
    """What the token address answered `request`, read by `deadline`; raises what urllib raises, or `TimeoutError`."""
    try:
        with _OPENER.open(request, timeout=TIMEOUT_S) as answer:
            return _issued(_body(answer, deadline))
    except urllib.error.HTTPError as err:
        with err:  # its body is read here or never
            return _failed(err, deadline)
