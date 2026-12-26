"""A call to the API: its address under the side's, a record's key in its path, its body, and no answer at all.

Every call goes through the kit's signed-in client (`ctx.http.signed_in`), which keeps it, a
redirect and a next link on the side's address and sends the side's sign-in (design decision 2).
A key goes into a path escaped whole, so it can never name another path (`with_key`); one that
could all the same (`..`, or none) is refused. The kit raises `Retry` for an answer that may
pass; `status_in` reads the status it names. No key, record or parameter reaches a reason: a call
is named by its path as the flow wrote it.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import date
from http.client import HTTPException
from typing import Protocol, cast
from urllib.parse import quote, urlencode

from fcon_connector_http.settings import HttpSettings
from fcon_sdk.boundary.web import WebAnswer
from fcon_sdk.changes import Record, Retry
from fcon_sdk.connectors import Context
from fcon_sdk.core.exact_json import exact_json
from fcon_sdk.errors import FlowCodeError

JSON = "application/json"
KEY = "{key}"  # where a path a flow gives takes a record's key
_PATH = re.compile(r"/(?!/)[^\s#\x00-\x1f\x7f]*")
_ANSWERED = re.compile(r" answered (\d{3})$")  # how the kit's client words an answer that may pass
_NAMES_ANOTHER_PATH = frozenset({"", ".", ".."})  # keys an address resolves away, escaped or not


class SignedInWeb(Protocol):
    """The part of the kit's web client (`ctx.http`) the package calls: signed-in calls to the side's address."""

    def signed_in(
        self, method: str, url: str, *, headers: Mapping[str, str] | None = None, body: bytes | None = None
    ) -> WebAnswer:
        """Calls `url` signed in as the side is and gives the answer."""
        ...


class WebContext(Context, Protocol):
    """A connector's `ctx` with the kit's web client, as the package host and the engine hand it."""

    http: SignedInWeb


class KeyNotInPath(ValueError):
    """A record's key can't be put in a path: it is empty, only dots, or not text a path can hold."""


class BodyNotJson(ValueError):
    """A record holds a value JSON has no spelling for."""


@dataclass(frozen=True)
class Request:
    """A call for one page of a list, as a flow's own function is given it and gives the next: its address, its parameters."""

    url: str
    params: Mapping[str, object] = field(default_factory=dict[str, object])

    def with_params(self, **params: object) -> Request:
        """The same call with these parameters set, the others kept."""
        return replace(self, params={**self.params, **params})

    @property
    def address(self) -> str:
        """The whole address called, its parameters escaped."""
        return with_params(self.url, self.params)


def _spelled(value: object) -> object:
    """A parameter's value as an address spells it: true and false as JSON does, a list as its values, others as text."""
    if isinstance(value, bool):
        return str(value).lower()
    return [_spelled(each) for each in cast(list[object], value)] if isinstance(value, list | tuple) else value


def with_params(url: str, params: Mapping[str, object]) -> str:
    """The address with the parameters added to its own."""
    if not params:
        return url
    query = urlencode({name: _spelled(value) for name, value in params.items()}, doseq=True)
    return f"{url}{'&' if '?' in url else '?'}{query}"


def with_key(path: str, key: str) -> str:
    """The path with `key`, escaped whole, where it says `{key}`; raises `KeyNotInPath` for one that could name another path."""
    if key in _NAMES_ANOTHER_PATH:
        raise KeyNotInPath
    try:
        return path.replace(KEY, quote(key, safe=""))
    except UnicodeEncodeError:
        raise KeyNotInPath from None


def checked_path(option: str, path: object, *, needs_key: bool = False) -> str:
    """The path a flow gives as `option`, under the connection's address.

    Raises `FlowCodeError` for one that is not such a path, or that must say `{key}` and doesn't.
    """
    if not isinstance(path, str) or not _PATH.fullmatch(path):
        raise FlowCodeError(
            "bad-path",
            option,
            f"{path!r} is not a path under the connection's address",
            'Give one that starts with "/", such as "/orders"; the operator sets the address.',
        )
    if needs_key and KEY not in path:
        raise FlowCodeError(
            "path-without-key",
            option,
            f"{path!r} does not say where a record's key goes",
            'Write {key} there, such as "/orders/{key}".',
        )
    return path


def _plain(value: object) -> object:
    """The value with every time and day in it as its ISO 8601 text, for JSON."""
    if isinstance(value, date):  # a datetime is one too
        return value.isoformat()
    if isinstance(value, Mapping):
        return {name: _plain(each) for name, each in cast(Mapping[str, object], value).items()}
    return [_plain(each) for each in cast(list[object], value)] if isinstance(value, list | tuple) else value


def body_of(record: Record) -> bytes:
    """The record as a call's JSON body, a decimal as the number it spells; raises `BodyNotJson` for one JSON can't spell."""
    try:
        return exact_json(_plain(record)).encode()
    except TypeError, ValueError:
        raise BodyNotJson from None


def status_in(retry: Retry) -> int | None:
    """The status of the answer the kit's client raised `retry` for; None when there was no answer."""
    found = _ANSWERED.search(retry.reason)
    return None if found is None else int(found.group(1))


class Api:
    """The API one task's calls go to, at its side's address."""

    def __init__(self, ctx: Context) -> None:
        self._http = cast(WebContext, ctx).http
        self._base_url = cast(HttpSettings, ctx.settings).base_url.rstrip("/")

    def url(self, path: str) -> str:
        """The address of a path the flow gives."""
        return self._base_url + path

    def get(self, url: str) -> WebAnswer:
        """The answer to a GET of a whole address; raises as `send` does."""
        return self._called("GET", url, {}, None)

    def send(
        self, method: str, path: str, body: bytes | None = None, headers: Mapping[str, str] | None = None
    ) -> WebAnswer:
        """The answer to a call of `path`, its body JSON.

        Raises as the kit's `signed_in` does, and `Retry` for a call cut off before its answer: it may have arrived.
        """
        content = {} if body is None else {"Content-Type": JSON}
        return self._called(method, self.url(path), {**content, **(headers or {})}, body)

    def _called(self, method: str, url: str, headers: Mapping[str, str], body: bytes | None) -> WebAnswer:
        """The answer to a signed-in call that takes JSON."""
        try:
            return self._http.signed_in(method, url, headers={"Accept": JSON, **headers}, body=body)
        except (OSError, HTTPException) as err:
            raise Retry(reason=f"{method} got no answer: {type(err).__name__}") from None
