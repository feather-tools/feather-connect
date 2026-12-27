"""The OData client: every call through the iFlow's entry point, checked first, and SAP's JSON read strictly.

One `ODataClient` serves one read, list, fetch, check or block of postings, `what` naming it in
reasons ("reading the products", "posting the sales orders"). A call goes to
`<base_url>/http/fcon/<entry point>/<SAP path>` with the side's access token
(`ctx.http.signed_in`), only when the package's allow-list lets it through (design decision 4),
with `Accept`, the client's `X-Correlation-Id` (one new UUID per client) and `X-Fcon-Source`, the
name of the dataset, operation or check calling. `rows` reads one query's rows, following SAP's
`__next` and refusing more rows than `$top` asked for; `get` gives any other answer. `post` sends
a document as JSON with SAP's security token and session, fetched once per client and fetched
again once when SAP refuses it (sap-s4-cpi-writes, design decision 2); the token and the cookies
stay in the client, never logged or in a reason. No call names a key in its path: a key goes in a
`$filter`. A refusal fails as `refusals` says. SAP's answers are outside input: JSON parsed
strictly, its shape checked.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Protocol, cast
from urllib.parse import quote, unquote, urlencode
from uuid import uuid4

from fcon_connector_sap_s4_cpi.allow_list import ALLOW_LIST, EntryPoint
from fcon_connector_sap_s4_cpi.refusals import refused
from fcon_connector_sap_s4_cpi.settings import SapS4CpiSettings
from fcon_sdk.boundary.web import WebAnswer
from fcon_sdk.changes import Fail, Retry
from fcon_sdk.connectors import Context

type Row = dict[str, object]

JSON = "application/json"
# How long a post with no answer waits before its retry looks for it in SAP: longer than SAP lets one
# request run (its default is 10 minutes), so the post has committed or failed by then (review round 2).
UNSURE_WAIT = timedelta(minutes=15)
CSRF = "X-CSRF-Token"  # SAP's security token header: "Fetch" asks for one, "Required" refuses one
FORBIDDEN = 403
SERVICES = "sap/opu/odata/"  # where SAP's OData services are, under the entry point as under SAP's own address
_PATH_SAFE = "/$"  # what a path keeps as it is: its slashes, $metadata
_QUERY_SAFE = "$',()"  # what a query keeps as it is: the options' names, a quoted literal


class SignedInWeb(Protocol):
    """The part of the kit's web client (`ctx.http`) the package calls: signed-in calls to the side's base address."""

    def signed_in(
        self, method: str, url: str, *, headers: Mapping[str, str] | None = None, body: bytes | None = None
    ) -> WebAnswer:
        """Calls `url` with the side's access token, sending `body` if given, and gives the answer."""
        ...


class WebContext(Context, Protocol):
    """A connector's `ctx` with the kit's web client, as the package host and the engine hand it."""

    http: SignedInWeb


@dataclass(frozen=True)
class SecurityToken:
    """SAP's security token and the session it belongs to, as the `Cookie` header sends it back: secrets for a block."""

    token: str = field(repr=False)
    cookies: str = field(repr=False)


def _strict(_: str) -> object:
    """Refuses `NaN` and `Infinity`, which JSON does not have."""
    raise ValueError("not JSON")


class ODataClient:
    """The calls of one read, list, fetch or check through an entry point of the iFlow, all with one correlation id."""

    def __init__(self, ctx: Context, what: str, entry_point: EntryPoint = "read") -> None:
        self._ctx = cast(WebContext, ctx)
        self._settings = cast(SapS4CpiSettings, ctx.settings)
        self.what = what
        self.entry_point: EntryPoint = entry_point
        self.correlation_id = str(uuid4())
        self._token: SecurityToken | None = None

    def rows(self, path: str, query: Mapping[str, str]) -> list[Row]:
        """The rows of one query of the entity set at `path`, SAP's next pages followed, after an empty one too; at most `$top`.

        Every page is read or the query fails: a part of the rows taken for all of them would have
        a full comparison delete the rest.
        """
        top = int(query.get("$top", "0")) or None
        rows: list[Row] = []
        followed: set[str] = set()  # the next pages asked for, each once, so a read always ends
        answer = self.get(path, _encoded({**query, "$format": "json"}))
        while True:
            found = self._results(answer)
            rows.extend(cast(list[Row], found.get("results")))
            if top is not None and len(rows) > top:
                raise Fail(f"SAP gave more than the {top} rows asked for, {self.what}")
            next_url = found.get("__next")
            if next_url is None:
                return rows
            if str(next_url) in followed:
                raise Fail(f"SAP gave the same next page twice, {self.what}")
            followed.add(str(next_url))
            answer = self.get(*self._next(str(next_url)))

    def get(self, path: str, query: str = "", accept: str = JSON, *, what: str | None = None) -> WebAnswer:
        """The answer to a GET of `path` with the encoded `query`; raises `Fail` when CPI or SAP refused it.

        `what` names this call in a refusal's reason, when it is not the client's `what`.
        """
        return self._checked(self._sent("GET", path, query, {"Accept": accept}), what)

    def post(self, path: str, document: Mapping[str, object]) -> WebAnswer:
        """SAP's answer to a POST of `document` as JSON to the entity set at `path`, for the caller to judge.

        Sent with the client's security token, fetched at its first post; a token SAP refuses is
        fetched again once and the post sent again. Raises `Fail` when SAP refuses that one too,
        when the post is off the allow-list, and as `fetch_token` does.
        """
        self._check_allowed("POST", path)  # before the token is fetched for it
        if self._token is None:
            self._token = self.fetch_token(path)
        answer = self._posted(path, document, self._token)
        if not _token_refused(answer):
            return answer
        self._token = self.fetch_token(path)
        answer = self._posted(path, document, self._token)
        if _token_refused(answer):
            raise Fail(f"SAP refused the security token for {self.what}, after fetching it again")
        return answer

    def fetch_token(self, path: str, *, what: str | None = None) -> SecurityToken:
        """SAP's security token and session, fetched by a GET of the entity set at `path` that reads nothing.

        Raises `Fail` when CPI or SAP refused the fetch, or SAP gave no token, naming `what` (else
        the client's what).
        """
        answer = self._checked(self._sent("GET", path, _encoded({"$top": "0"}), {CSRF: "Fetch"}), what)
        token = answer.headers.get(CSRF.lower(), "")
        if not token:
            raise Fail(f"SAP gave no security token for {what or self.what}")
        cookies = [line.split(";", 1)[0].strip() for line in answer.headers.get("set-cookie", "").splitlines()]
        return SecurityToken(token, "; ".join(cookie for cookie in cookies if cookie))

    def json(self, answer: WebAnswer) -> object:
        """The answer's body as JSON, parsed strictly; raises `Fail` for one that is not."""
        try:
            return cast(object, json.loads(answer.body, parse_constant=_strict))
        except ValueError:  # not JSON, or not UTF-8 text
            raise self._not_odata() from None

    def _posted(self, path: str, document: Mapping[str, object], token: SecurityToken) -> WebAnswer:
        """The answer to a POST of `document` to `path` with `token`, its session's cookies too when it has some.

        A post with no answer (`Retry`) is retried after `UNSURE_WAIT` at the least.
        """
        headers = {"Content-Type": JSON, CSRF: token.token} | ({"Cookie": token.cookies} if token.cookies else {})
        try:
            return self._sent("POST", path, "", headers, json.dumps(document, allow_nan=False).encode())
        except Retry as unanswered:  # SAP may still be posting it: the retry's search must come after
            raise Retry(max(unanswered.after or UNSURE_WAIT, UNSURE_WAIT), unanswered.reason) from unanswered

    def _sent(
        self,
        method: str,
        path: str,
        query: str = "",
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
    ) -> WebAnswer:
        """The answer to `method` on `path`, sent only when the allow-list lets it through, with `headers` added."""
        self._check_allowed(method, path)
        url = f"{self._settings.base_url.rstrip('/')}/http/fcon/{self.entry_point}/{quote(path, safe=_PATH_SAFE)}"
        sent = {
            "Accept": JSON,
            "X-Correlation-Id": self.correlation_id,
            "X-Fcon-Source": self._ctx.log.name.removeprefix("fcon.flow."),
            **(headers or {}),
        }
        return self._ctx.http.signed_in(method, f"{url}?{query}" if query else url, headers=sent, body=body)

    def _check_allowed(self, method: str, path: str) -> None:
        """Raises `Fail` for `method` on `path` when the package's allow-list does not let it through the entry point."""
        if not ALLOW_LIST.allows(self.entry_point, method, unquote(path)):
            raise Fail(
                f"the package's allow-list does not let {method} {unquote(path)} "
                f"through the {self.entry_point} entry point"
            )

    def _checked(self, answer: WebAnswer, what: str | None = None) -> WebAnswer:
        """The answer, when it is not a refusal; raises `Fail` saying who refused `what` (else the client's)."""
        if not 200 <= answer.status < 300:  # the success statuses
            raise refused(answer, what or self.what, self.entry_point)
        return answer

    def _data(self, answer: WebAnswer) -> object:
        """The `d` of SAP's OData V2 JSON answer."""
        spelled = self.json(answer)
        if not isinstance(spelled, dict) or "d" not in spelled:
            raise self._not_odata()
        return cast(Row, spelled)["d"]

    def _results(self, answer: WebAnswer) -> Row:
        """The `d` of an entity set's answer, its `results` checked to be a list of objects."""
        found = self._data(answer)
        results = cast(Row, found).get("results") if isinstance(found, dict) else None
        if not isinstance(results, list) or not all(isinstance(row, dict) for row in cast(list[object], results)):
            raise self._not_odata()
        return cast(Row, found)

    def _next(self, next_url: str) -> tuple[str, str]:
        """The path and encoded query of SAP's next page, under the entry point.

        Raises `Fail` for one elsewhere or off the allow-list, never repeating it: it may hold a key.
        """
        start = next_url.find(SERVICES)
        path, _, query = next_url[start:].partition("?")
        if start < 0 or not ALLOW_LIST.allows(self.entry_point, "GET", unquote(path)):
            raise Fail(f"SAP gave a next page outside its OData services, {self.what}")
        return path, query

    def _not_odata(self) -> Fail:
        """The failure of an answer that is not SAP's OData JSON."""
        return Fail(f"the answer to {self.what} is not SAP's OData JSON")


def _token_refused(answer: WebAnswer) -> bool:
    """Whether SAP refused the security token sent: 403 with `X-CSRF-Token: Required`."""
    return answer.status == FORBIDDEN and answer.headers.get(CSRF.lower(), "").lower() == "required"


def _encoded(query: Mapping[str, str]) -> str:
    """Query options as a URL's query: spaces and other characters escaped, OData's `$` and quotes kept."""
    return urlencode(query, quote_via=quote, safe=_QUERY_SAFE)
