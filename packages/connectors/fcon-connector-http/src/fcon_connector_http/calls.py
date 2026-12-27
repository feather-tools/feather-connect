"""A call to the API: its address under the side's, a record's key in its path, its body, and no answer at all.

Every call goes through the kit's signed-in client (`ctx.http.signed_in`), which keeps it, a
redirect and a next link on the side's address and sends the side's sign-in (design decision 2).
A path a flow gives has two places to fill: `{key}`, always the hub's key, and `{id}`, the id the API
gave a record it created. What goes there is escaped whole, so it can never name another path
(`filled`); what could all the same (`..`, or nothing) is refused. No key, record or parameter
reaches a reason: a call is named by its path as the flow wrote it.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import date
from http.client import HTTPException
from typing import Protocol, cast
from urllib.parse import quote, urlencode

from fcon_connector_http.refusals import SetAside
from fcon_connector_http.settings import HttpSettings
from fcon_sdk.boundary.web import PassingAnswer, WebAnswer
from fcon_sdk.changes import Record, Retry
from fcon_sdk.connectors import Context
from fcon_sdk.core.exact_json import exact_json
from fcon_sdk.errors import FlowCodeError

JSON = "application/json"
KEY = "{key}"  # where a path takes the hub's key for a record
ID = "{id}"  # where a path takes the API's own id for a record it created
_PATH = re.compile(r"/(?!/)[^\s#\x00-\x1f\x7f]*")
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


def filled(path: str, place: str, value: str) -> str:
    """The path with `value`, escaped whole, at its `place`, `{key}` or `{id}`.

    Raises `SetAside` for a value that could name another path, or that a path can't hold.
    """
    try:
        if value not in _NAMES_ANOTHER_PATH:
            return path.replace(place, quote(value, safe=""))
    except UnicodeEncodeError:
        pass  # refused below, as one of dots is
    raise SetAside(f"its {place.strip('{}')} can't be put in a path: it is empty, only dots, or not text")


def checked_path(option: str, path: object) -> str:
    """The path a flow gives as `option`; raises `FlowCodeError` for one that is not under the connection's address."""
    if isinstance(path, str) and _PATH.fullmatch(path):
        return path
    raise FlowCodeError(
        "bad-path",
        option,
        f"{path!r} is not a path under the connection's address",
        'Give one that starts with "/", such as "/orders"; the operator sets the address.',
    )


def checked_key_path(option: str, path: object) -> str:
    """The path of one record a flow gives as `option`; raises `FlowCodeError` for one that doesn't say `{key}`."""
    checked = checked_path(option, path)
    if KEY in checked:
        return checked
    raise FlowCodeError(
        "path-without-key",
        option,
        f"{path!r} does not say where a record's key goes",
        'Write {key} there, such as "/orders/{key}".',
    )


def _plain(value: object) -> object:
    """The value with every time and day in it as its ISO 8601 text, for JSON."""
    if isinstance(value, date):  # a datetime is one too
        return value.isoformat()
    if isinstance(value, Mapping):
        return {name: _plain(each) for name, each in cast(Mapping[str, object], value).items()}
    return [_plain(each) for each in cast(list[object], value)] if isinstance(value, list | tuple) else value


def body_of(record: Record) -> bytes:
    """The record as a call's JSON body, a decimal as the number it spells; raises `SetAside` for one JSON can't spell."""
    try:
        return exact_json(_plain(record)).encode()
    except TypeError, ValueError:
        raise SetAside("it holds a value that can't be written as JSON") from None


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

    def read(self, url: str, what: str) -> WebAnswer:
        """As `get`; an answer that may pass, or none, raises `Retry` naming `what` was read, and the status."""
        try:
            return self.get(url)
        except PassingAnswer as err:
            raise Retry(err.after, f"{what} answered {err.status}") from None
        except Retry as err:
            raise Retry(err.after, f"{what}: {err.reason}") from None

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
