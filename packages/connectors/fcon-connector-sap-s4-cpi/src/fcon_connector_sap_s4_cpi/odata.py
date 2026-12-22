"""The OData client: every call of a read through the iFlow's entry point, checked first, and SAP's JSON read strictly.

One `ODataClient` serves one read, list, fetch or check, `what` naming it in reasons ("reading
the products"). A call goes to `<base_url>/http/fcon/<entry point>/<SAP path>` with the side's
access token (`ctx.http.signed_in`), only when the package's allow-list lets it through (design
decision 4), with `Accept`, the read's `X-Correlation-Id` (one new UUID per client) and
`X-Fcon-Source`, the name of the dataset or check reading. `rows` reads one query's rows,
following SAP's `__next` and refusing more rows than `$top` asked for; `get` gives any other
answer. No call names a key in its path: a key goes in a `$filter`. A refusal fails as
`refusals` says. SAP's answers are outside input: JSON parsed strictly, its shape checked.
"""

import json
from collections.abc import Mapping
from typing import Protocol, cast
from urllib.parse import quote, unquote, urlencode
from uuid import uuid4

from fcon_connector_sap_s4_cpi.allow_list import ALLOW_LIST, EntryPoint
from fcon_connector_sap_s4_cpi.refusals import refused
from fcon_connector_sap_s4_cpi.settings import SapS4CpiSettings
from fcon_sdk.boundary.web import WebAnswer
from fcon_sdk.changes import Fail
from fcon_sdk.connectors import Context

type Row = dict[str, object]

JSON = "application/json"
SERVICES = "sap/opu/odata/"  # where SAP's OData services are, under the entry point as under SAP's own address
_PATH_SAFE = "/$"  # what a path keeps as it is: its slashes, $metadata
_QUERY_SAFE = "$',()"  # what a query keeps as it is: the options' names, a quoted literal


class SignedInWeb(Protocol):
    """The part of the kit's web client (`ctx.http`) the package calls: signed-in calls to the side's base address."""

    def signed_in(self, method: str, url: str, *, headers: Mapping[str, str] | None = None) -> WebAnswer:
        """Calls `url` with the side's access token and gives the answer."""
        ...


class WebContext(Context, Protocol):
    """A connector's `ctx` with the kit's web client, as the package host and the engine hand it."""

    http: SignedInWeb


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
        return self._checked(self._sent(path, query, accept), what)

    def json(self, answer: WebAnswer) -> object:
        """The answer's body as JSON, parsed strictly; raises `Fail` for one that is not."""
        try:
            return cast(object, json.loads(answer.body, parse_constant=_strict))
        except ValueError:  # not JSON, or not UTF-8 text
            raise self._not_odata() from None

    def _sent(self, path: str, query: str, accept: str) -> WebAnswer:
        """The answer to a GET of `path`, sent only when the allow-list lets it through."""
        if not ALLOW_LIST.allows(self.entry_point, "GET", unquote(path)):
            raise Fail(
                f"the package's allow-list does not let GET {unquote(path)} through the {self.entry_point} entry point"
            )
        url = f"{self._settings.base_url.rstrip('/')}/http/fcon/{self.entry_point}/{quote(path, safe=_PATH_SAFE)}"
        headers = {
            "Accept": accept,
            "X-Correlation-Id": self.correlation_id,
            "X-Fcon-Source": self._ctx.log.name.removeprefix("fcon.flow."),
        }
        return self._ctx.http.signed_in("GET", f"{url}?{query}" if query else url, headers=headers)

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


def _encoded(query: Mapping[str, str]) -> str:
    """Query options as a URL's query: spaces and other characters escaped, OData's `$` and quotes kept."""
    return urlencode(query, quote_via=quote, safe=_QUERY_SAFE)
