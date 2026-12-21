"""The shared web client, `ctx.http`: how every connector calls a web API, counted for the budgets (R13.10, R13.2; #42 point 7).

Built on the standard library, so a package needs nothing more. Each call adds its declared cost
to a count the host reports with the next block (`take_calls`), whether or not it succeeds, since
the other system counted it too. An answer that may change on its own is a passing error,
raised as `Retry` (#42 point 4): a timeout, a refused connection, 408, 425, 429 and 5xx, with the
wait the other system asked for in `Retry-After`. Every other answer, 4xx included, is returned
for the connector to judge. Only http and https addresses are called.
"""

import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from email.message import Message
from urllib.parse import urlsplit

from fcon_sdk.changes import Retry
from fcon_sdk.values import is_count

_PASSING = frozenset({408, 425, 429})
TIMEOUT_S = 30.0


@dataclass(frozen=True)
class WebAnswer:
    """What the other system answered: its status, its headers (names in lower case) and its body."""

    status: int
    headers: Mapping[str, str]
    body: bytes = field(repr=False)


def origin_of(url: str) -> str:
    """An address's origin, its scheme, host and port, in lower case: where a signed-in call may go."""
    parts = urlsplit(url)
    port = "" if parts.port is None else f":{parts.port}"
    return f"{parts.scheme.lower()}://{(parts.hostname or '').lower()}{port}"


def _retry_after(headers: Message) -> timedelta | None:
    """The wait a `Retry-After` header asks for, when it gives whole seconds; None otherwise."""
    said = (headers.get("Retry-After") or "").strip()
    return timedelta(seconds=int(said)) if said.isdigit() else None


def _answer_or_retry(method: str, url: str, err: urllib.error.HTTPError) -> WebAnswer:
    """An error status as an answer, or `Retry` for one that may change on its own."""
    if err.code in _PASSING or err.code >= 500:
        raise Retry(_retry_after(err.headers), f"{method} {urlsplit(url).hostname} answered {err.code}") from None
    return WebAnswer(err.code, {k.lower(): v for k, v in err.headers.items()}, err.read())


class WebClient:
    """The client one task's connector calls web APIs through; it counts each call's cost."""

    def __init__(self) -> None:
        self._calls = 0

    def take_calls(self) -> int:
        """The cost of the calls made since the last time this was asked, counted from 0 again."""
        calls, self._calls = self._calls, 0
        return calls

    def request(  # noqa: PLR0913  # the parts of a call, each with a default; all but the first two by name
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
        timeout_s: float = TIMEOUT_S,
        cost: int = 1,
    ) -> WebAnswer:
        """Calls `url` and gives the answer; `cost` is what the call counts against the budget (R13.2).

        Raises `Retry` for a timeout, a refused connection, 408, 425, 429 and 5xx, and
        `ValueError` for an address that is not http or https, or a cost below 0.
        """
        if urlsplit(url).scheme not in ("http", "https"):
            raise ValueError(f"the shared web client calls only http and https addresses, not {url.split(':')[0]}")
        if not is_count(cost, 0):
            raise ValueError(f"a call's cost is a whole number of 0 or more, not {cost!r}")
        self._calls += cost
        call = urllib.request.Request(url, data=body, headers=dict(headers or {}), method=method)  # noqa: S310  # http and https only, checked above
        try:
            with urllib.request.urlopen(call, timeout=timeout_s) as answer:  # noqa: S310  # http and https only, checked above
                return WebAnswer(answer.status, {k.lower(): v for k, v in answer.headers.items()}, answer.read())
        except urllib.error.HTTPError as err:
            with err:  # its body is read here or never
                return _answer_or_retry(method, url, err)
        except (urllib.error.URLError, TimeoutError) as err:
            raise Retry(reason=f"{method} {urlsplit(url).hostname} could not be reached: {err}") from None
