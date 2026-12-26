"""The shared web client, `ctx.http`: how every connector calls a web API, counted for the budgets (R13.10, R13.2; #42 point 7).

Built on the standard library, so a package needs nothing more. Each call adds its declared cost
to a count the host reports with the next block (`CallMeter`), whether or not it succeeds, since
the other system counted it too. An answer that may change on its own is a passing error,
raised as `Retry` (#42 point 4): a timeout, a refused connection, 408, 425, 429 and 5xx, with the
wait the other system asked for in `Retry-After`. Every other answer, 4xx included, is returned
for the connector to judge. Only http and https addresses are called.

A connection that signs in with OAuth2 hands its task a `SignIn`: the access token the hub's
worker got, never the secrets it got it with (oauth2-tokens, design decision 7). `signed_in`
sends it as `Authorization: <scheme> <token>`, only to the side's base address's origin over
https (plain http only with the development setting), follows a redirect only within that
origin, and raises `TokenRejected` for a 401, which ends the task `token_rejected` (`endings`).

A task whose dataset or route names a budget hands the client a calls asker (call-budgets,
design decision 6). The client keeps the calls left in its block until they end, by its own
steady clock less a margin; a call costing more than it has left asks the supervisor for a new
block first, naming its cost and the calls spent since the last report (`Ask`), one ask at a time
when a connector calls from several threads. A wait or a
never is raised in that call as `BudgetWait` or `BudgetNeverFits`, which package code cannot
catch. Without an asker no call asks anything.
"""

import http.client
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from email.message import Message
from time import monotonic, sleep
from typing import Any, cast
from urllib.parse import urlsplit

from fcon_sdk.boundary.frames import ProtocolError
from fcon_sdk.changes import Fail, Retry
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.kit.sign_in import ACCESS_TOKEN
from fcon_sdk.values import is_count

_PASSING = frozenset({408, 425, 429})
_REJECTED = 401  # the system turned the access token down
TIMEOUT_S = 30.0
BLOCK_CALLS = 50  # the calls a block asks for, the most the supervisor grants (call-budgets, design decision 5)
CALLS_MARGIN_S = 0.5  # a block's calls are dropped this long before the supervisor said they end
UNUSABLE_GRANTS = 3  # grants ending before they can be used that a call waits out before it fails (convention 19)


@dataclass(frozen=True)
class WebAnswer:
    """What the other system answered: its status, its headers (names in lower case) and its body.

    A header the answer repeats holds every value: `set-cookie`'s joined by a line break, since a
    cookie's `Expires` holds a comma, any other's by `, ` (sap-s4-cpi-writes, design decision 6).
    """

    status: int
    headers: Mapping[str, str]
    body: bytes = field(repr=False)


class TokenRejected(Exception):
    """The other system turned down a signed-in call's access token (401): the task ends `token_rejected`."""

    def __init__(self) -> None:
        super().__init__("the system turned down the access token")


class BudgetStop(BaseException):
    """A call its task's budget cannot pay for: it waits (`BudgetWait`) or never fits (`BudgetNeverFits`).

    A `BaseException`, as `frames.ProtocolError` is, so package code's own `except Exception`
    cannot swallow it and carry on calling: the host ends the task with it (`endings`).
    """


class BudgetWait(BudgetStop):
    """The budget has no calls left until `until`: the task waits for it, spending no try."""

    def __init__(self, budget: str, until: datetime) -> None:
        super().__init__(f"waiting for budget {budget} until {until.isoformat()}")
        self.budget = budget
        self.until = until


class BudgetNeverFits(BudgetStop):
    """The call is over what the budget could ever give: the task fails for good."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Ask:
    """What a task asks its supervisor for: the calls it wants, what the asking call costs, the calls spent since the last report.

    `calls` are those counted since the host last reported any, so the supervisor gives back
    exactly what the block this ask replaces did not spend.
    """

    want: int
    cost: int
    calls: int


@dataclass(frozen=True)
class Grant:
    """Calls the supervisor granted a task's block, and the seconds they last from when they were asked for."""

    calls: int
    for_s: float


# Asks the supervisor for calls and gives the grant; raises `BudgetStop`.
type CallsAsker = Callable[[Ask], Grant]


@dataclass(frozen=True)
class SignIn:
    """A task's sign-in: the access token, the scheme it is sent after, the base address's origin, plain http allowed.

    `allow_http` is the development setting (FCON_SIGN_IN_ALLOW_HTTP), for simulated systems only.
    """

    access_token: str = field(repr=False)
    scheme: str
    origin: str
    allow_http: bool = False

    @classmethod
    def of_task(cls, spelled: object, secrets: Mapping[str, str]) -> SignIn | None:
        """The sign-in a task's `sign_in` field spells, with its secret `access_token`; None for a task that signs in no way."""
        if not isinstance(spelled, Mapping):
            return None
        given = cast(Mapping[str, Any], spelled)
        return cls(
            secrets.get(ACCESS_TOKEN, ""), str(given["scheme"]), str(given["origin"]), given.get("allow_http") is True
        )


def origin_of(url: str) -> str:
    """An address's origin, its scheme, host and port, in lower case: where a signed-in call may go."""
    parts = urlsplit(url)
    port = "" if parts.port is None else f":{parts.port}"
    return f"{parts.scheme.lower()}://{(parts.hostname or '').lower()}{port}"


def _headers(given: Message) -> dict[str, str]:
    """An answer's headers by their lower-case names, a repeated header's values joined as `WebAnswer` says."""
    values: dict[str, list[str]] = {}
    for name, value in given.items():
        values.setdefault(name.lower(), []).append(value)
    return {name: ("\n" if name == "set-cookie" else ", ").join(spelled) for name, spelled in values.items()}


def _retry_after(headers: Message) -> timedelta | None:
    """The wait a `Retry-After` header asks for, when it gives whole seconds; None otherwise."""
    said = (headers.get("Retry-After") or "").strip()
    return timedelta(seconds=int(said)) if said.isdigit() else None


def _answer_or_retry(method: str, url: str, err: urllib.error.HTTPError) -> WebAnswer:
    """An error status as an answer, or `Retry` for one that may change on its own."""
    if err.code in _PASSING or err.code >= 500:
        raise Retry(_retry_after(err.headers), f"{method} {urlsplit(url).hostname} answered {err.code}") from None
    return WebAnswer(err.code, _headers(err.headers), err.read())


def _elsewhere(url: str) -> Fail:
    """The refusal of a signed-in call, or a redirect, to an address outside the side's base address."""
    return Fail(f"a signed-in call may go only to the side's base address, not {origin_of(url)}")


class _CountedRedirects(urllib.request.HTTPRedirectHandler):
    """Pays for each redirect followed as another call (`pay`); for a signed-in call, only within its `origin`.

    The system answers each request a redirect makes, so each counts against the budget
    (adversarial round 3: else one call paid for could reach the system twice, past the limit).
    """

    def __init__(self, pay: Callable[[], None], origin: str | None = None) -> None:
        super().__init__()
        self._pay = pay
        self._origin = origin

    def redirect_request(  # noqa: PLR0913  # the base class's arguments
        self, req: urllib.request.Request, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> urllib.request.Request | None:  # Any: the base class's file and headers, passed on unread
        """The request to follow the redirect with, paid for; raises `Fail` when it leaves the origin, `BudgetStop` when unpaid."""
        if self._origin is not None and origin_of(newurl) != self._origin:
            raise _elsewhere(newurl)
        followed = super().redirect_request(req, fp, code, msg, headers, newurl)  # a redirect not followed raises
        fp.read()  # the redirect's own body first, so the call is paid for just before it is made
        self._pay()  # (adversarial round 4: paid earlier, it could land in the next window on an old grant)
        return followed


class CallMeter:
    """The cost of the calls one task's web client made since the host last reported them, safe across threads.

    The host keeps it (on its `Wire`) and reports what it takes with each block, ask and end; the
    package's `ctx.http` offers no public way to take or reset it (adversarial round 2: a connector
    that did would report its calls unspent and have them given back). This guards against a buggy
    package, not a hostile one, which could open its own sockets: that is host isolation's job.
    """

    def __init__(self) -> None:
        self._calls = 0
        self._lock = threading.Lock()

    def add(self, cost: int) -> None:
        """Counts a call of `cost`."""
        with self._lock:
            self._calls += cost

    def take(self) -> int:
        """The cost counted since the last time this was asked, counted from 0 again."""
        with self._lock:
            calls, self._calls = self._calls, 0
        return calls


class WebClient:
    """The client one task's connector calls web APIs through; it counts each call's cost and signs in when it can.

    `asker`, given only for a task with a budget, is how it asks the supervisor for calls; `meter`
    counts what each call cost, for the host to report (a fresh one when none is given).
    """

    def __init__(
        self, sign_in: SignIn | None = None, asker: CallsAsker | None = None, meter: CallMeter | None = None
    ) -> None:
        self._meter = CallMeter() if meter is None else meter
        self._sign_in = sign_in
        self._opener = urllib.request.build_opener(_CountedRedirects(self._redirected))
        self._signed_opener = (
            None
            if sign_in is None
            else urllib.request.build_opener(_CountedRedirects(self._redirected, sign_in.origin))
        )
        self._asker = asker
        self._is_closed = False
        self._calls_left = 0
        self._calls_end_at = 0.0  # on the steady clock
        self._lock = (
            threading.Lock()
        )  # held across a call's pay, ask and answer: a connector may call from many threads

    def __copy__(self) -> WebClient:
        """Refuses: a copy would carry its own count of the block's calls left, and spend them twice (round 5)."""
        raise TypeError("a task's web client is not copied: call through ctx.http itself")

    def __deepcopy__(self, _memo: dict[int, object]) -> WebClient:
        """Refuses, as `__copy__` does."""
        return self.__copy__()

    def close(self) -> None:
        """Ends the client with its task: what was left of its block is dropped, and it makes no more calls.

        The supervisor gives back what the block did not spend when the task's block ends, so a
        connector that kept this client must not spend it (adversarial round 3).
        """
        with self._lock:
            self._is_closed = True
            self._calls_left, self._calls_end_at = 0, 0.0

    def _redirected(self) -> None:
        """Pays for a redirect followed as another call of cost 1, and counts it."""
        with self._lock:
            self._pay(1)
            self._meter.add(1)

    def _pay(self, cost: int) -> None:
        """Takes `cost` from the block's calls left, asking for a new block when too few are left or they ended.

        A new block replaces what was left: the supervisor gives back what a block did not spend.
        A block granted with less time left than the margin is waited out, until its window ends,
        and asked for again, so no call is paid from a window that has ended; after
        `UNUSABLE_GRANTS` such waits the call fails, `BudgetNeverFits`, rather than wait for ever.
        Called with the lock held. Raises `Fail` once the client's task has ended (`close`).
        """
        if self._is_closed:
            raise Fail("this web client's task has ended: call through the ctx.http of the task at hand")
        asker = self._asker
        if asker is None or cost == 0:
            return
        if monotonic() >= self._calls_end_at:
            self._calls_left = 0
        if cost > self._calls_left:
            self._take_block(asker, Ask(max(cost, BLOCK_CALLS), cost, self._meter.take()))
        for _ in range(UNUSABLE_GRANTS):  # granted too near its window's end to use: wait for the next
            if monotonic() < self._calls_end_at:
                break
            sleep(max(0.0, self._calls_end_at + CALLS_MARGIN_S - monotonic()))
            self._take_block(asker, Ask(max(cost, BLOCK_CALLS), cost, self._meter.take()))
        if monotonic() >= self._calls_end_at:
            raise BudgetNeverFits(
                f"{UNUSABLE_GRANTS + 1} grants of calls in a row ended before a call could use them: this worker "
                "reaches its supervisor too slowly; check the worker's machine, then retry"
            )
        self._calls_left -= cost

    def _take_block(self, asker: CallsAsker, ask: Ask) -> None:
        """Asks the supervisor for a block and keeps the grant; raises `ProtocolError` for fewer calls than the ask's cost."""
        asked_at = monotonic()
        self._calls_left = 0  # the supervisor gives back what was left when asked again, granted or not
        grant = asker(ask)
        if grant.calls < ask.cost:
            raise ProtocolError(f"the supervisor granted {grant.calls} calls to a call costing {ask.cost}")
        self._calls_left = grant.calls
        self._calls_end_at = asked_at + grant.for_s - CALLS_MARGIN_S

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
        `ValueError` for an address that is not http or https, or a cost below 0; for a task with
        a budget, `BudgetWait` or `BudgetNeverFits` before a call the budget cannot pay for.
        """
        call = self._counted(method, url, headers, body, cost)
        return self._sent(self._opener.open, call, timeout_s)

    def signed_in(  # noqa: PLR0913  # the parts of a call, each with a default; all but the first two by name
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
        timeout_s: float = TIMEOUT_S,
        cost: int = 1,
    ) -> WebAnswer:
        """Calls `url` with the side's access token, as `request` does, and gives the answer.

        Raises `Fail` for an address, or a redirect, outside the side's base address's origin, or
        over plain http without the development setting, before anything is sent there;
        `TokenRejected` when the system turns the token down (401); `FlowCodeError`
        (`not-signed-in`) for a connector whose connection signs in no way; and as `request` does.
        """
        sign_in = self._sign_in
        if sign_in is None or self._signed_opener is None:
            raise FlowCodeError(
                "not-signed-in",
                "ctx.http.signed_in",
                "the connection signs in no way, so there is no access token to send",
                "Call ctx.http.request, or declare the package's sign_in=OAuth2(...).",
            )
        if origin_of(url) != sign_in.origin:
            raise _elsewhere(url)
        if urlsplit(url).scheme.lower() != "https" and not sign_in.allow_http:
            raise Fail("a signed-in call must use https")
        signed = {**(headers or {}), "Authorization": f"{sign_in.scheme} {sign_in.access_token}"}
        answer = self._sent(self._signed_opener.open, self._counted(method, url, signed, body, cost), timeout_s)
        if answer.status == _REJECTED:
            raise TokenRejected
        return answer

    def _counted(
        self, method: str, url: str, headers: Mapping[str, str] | None, body: bytes | None, cost: int
    ) -> urllib.request.Request:
        """The call to make, paid from the block and its cost counted.

        Raises `ValueError` for an address not http or https, or a cost below 0, and `BudgetStop`
        for a call the budget cannot pay for, which is neither made nor counted.
        """
        if urlsplit(url).scheme not in ("http", "https"):
            raise ValueError(f"the shared web client calls only http and https addresses, not {url.split(':')[0]}")
        if not is_count(cost, 0):
            raise ValueError(f"a call's cost is a whole number of 0 or more, not {cost!r}")
        call = urllib.request.Request(url, data=body, headers=dict(headers or {}), method=method)  # noqa: S310  # http and https only, checked above
        with self._lock:  # paid for last, just before it is sent (adversarial round 5)
            self._pay(cost)
            self._meter.add(cost)
        return call

    @staticmethod
    def _received(open_: Any, call: urllib.request.Request, timeout_s: float) -> WebAnswer:  # Any: as `_sent`
        """Sends the call and reads its whole answer, an error status's body too, for `_sent` to judge a cut one."""
        try:
            with open_(call, timeout=timeout_s) as answer:
                return WebAnswer(answer.status, _headers(answer.headers), answer.read())
        except urllib.error.HTTPError as err:
            with err:  # its body is read here or never
                return _answer_or_retry(call.get_method(), call.full_url, err)

    @staticmethod
    def _sent(
        open_: Any, call: urllib.request.Request, timeout_s: float
    ) -> WebAnswer:  # Any: urlopen, or an opener's open
        """Sends the call and gives the answer; raises `Retry` for one that may change on its own or no answer."""
        method, url = call.get_method(), call.full_url
        try:
            return WebClient._received(open_, call, timeout_s)
        except (urllib.error.URLError, TimeoutError) as err:
            raise Retry(reason=f"{method} {urlsplit(url).hostname} could not be reached: {err}") from None
        except (http.client.HTTPException, ConnectionError) as err:  # dropped or cut short after the call was sent
            raise Retry(
                reason=f"{method} {urlsplit(url).hostname} gave no whole answer: {type(err).__name__}"
            ) from None
