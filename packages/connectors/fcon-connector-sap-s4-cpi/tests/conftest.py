"""Fixtures of the SAP S4 CPI connector's inner tests: a `ctx` whose web client is a fake of the kit's (ADR 0040).

`FakeWeb` stands for `ctx.http`, the system boundary: each signed-in call is recorded as a
`Call`, and answered by the test's `answer` function with a `WebAnswer`, as the kit's client
would give it. The product never imports the simulator; these tests answer as SAP and CPI do.
`context` makes a `FakeContext` for a side with settings of its own; `odata`, `refusal` and
`odata_error` build the answers.
"""

import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol
from urllib.parse import parse_qsl, unquote, urlsplit

import pytest

from fcon_connector_sap_s4_cpi import SapS4CpiSettings
from fcon_sdk.boundary.web import WebAnswer
from fcon_sdk.settings import Settings

BASE_URL = "https://tenant.it-cpi.example.test"
READ_ENTRY = f"{BASE_URL}/http/fcon/read/"
WRITE_ENTRY = f"{BASE_URL}/http/fcon/write/"
ENTRY_POINTS = "/http/fcon/"  # under the base address, each entry point's name
NOW = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)  # the tests' clock


@dataclass(frozen=True)
class Call:
    """One signed-in call a connector made: its method, address, headers and body."""

    method: str
    url: str
    headers: Mapping[str, str]
    body: bytes | None = None

    @property
    def entry_point(self) -> str:
        """The iFlow's entry point called: "read" or "write"."""
        return urlsplit(self.url).path.removeprefix(ENTRY_POINTS).split("/", 1)[0]

    @property
    def path(self) -> str:
        """The SAP path under the entry point, decoded: `sap/opu/odata/sap/API_PRODUCT_SRV/A_Product`."""
        return unquote(urlsplit(self.url).path.removeprefix(f"{ENTRY_POINTS}{self.entry_point}/"))

    @property
    def json(self) -> object:
        """The body sent, as JSON."""
        return json.loads(self.body or b"null")

    @property
    def query(self) -> dict[str, str]:
        """The call's query options, decoded: `{"$top": "200", ...}`."""
        return dict(parse_qsl(urlsplit(self.url).query))


type Answer = Callable[[Call], WebAnswer]


@dataclass
class FakeWeb:
    """The kit's web client as a connector sees it: records each signed-in call, answered by `answer`."""

    answer: Answer
    calls: list[Call] = field(default_factory=list[Call])

    def signed_in(  # the kit's client's parts of a call
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
        timeout_s: float = 30.0,
        cost: int = 1,
    ) -> WebAnswer:
        call = Call(method, url, dict(headers or {}), body)
        self.calls.append(call)
        return self.answer(call)


@dataclass
class FakeContext:
    """A connector's `ctx`: a side's settings, a logger named as the host names it, the clock, the fake web client."""

    settings: Settings | None
    http: FakeWeb
    log: logging.Logger
    cancelled: bool = False

    def clock(self) -> datetime:
        return NOW


class MakeContext(Protocol):
    """Makes a `ctx` answering each call with `answer`, its logger `fcon.flow.<name>`, its settings from `given`."""

    def __call__(self, answer: Answer, name: str = "products", **given: str) -> FakeContext: ...


def side(**given: str) -> SapS4CpiSettings:
    """A read side's settings as the package's host has them: the base address, and what the test gives."""
    values = {"base_url": BASE_URL, **given}
    resolved = SapS4CpiSettings.resolve(
        environment=values, worker_only=frozenset({"token_url", "client_id", "client_secret"})
    ).values
    assert isinstance(resolved, SapS4CpiSettings)
    return resolved


@pytest.fixture
def context() -> MakeContext:
    """Makes a `ctx` answering each call with `answer`, its logger `fcon.flow.<name>`, its settings from `given`."""

    def make(answer: Answer, name: str = "products", **given: str) -> FakeContext:
        return FakeContext(side(**given), FakeWeb(answer), logging.getLogger(f"fcon.flow.{name}"))

    return make


def answer_of(status: int, body: object, headers: Mapping[str, str] | None = None) -> WebAnswer:
    """An answer with a JSON body (a text body as it is), its headers in lower case as the kit gives them."""
    raw = body.encode() if isinstance(body, str) else json.dumps(body).encode()
    return WebAnswer(status, {name.lower(): value for name, value in (headers or {}).items()}, raw)


def odata(rows: list[dict[str, object]], next_url: str | None = None) -> WebAnswer:
    """SAP's answer to a read of an entity set: `{"d": {"results": [...]}}`, with `__next` when given."""
    found: dict[str, object] = {"results": rows}
    if next_url is not None:
        found["__next"] = next_url
    return answer_of(200, {"d": found}, {"X-Fcon-Source": "sap"})


def odata_error(message: str) -> dict[str, object]:
    """SAP's OData V2 error object saying `message`."""
    return {"error": {"code": "SY/530", "message": {"lang": "en", "value": message}}}


def refusal(status: int, body: object, source: str | None) -> WebAnswer:
    """A refusal with `status` and `body`, marked as `source`'s ("cpi", "sap") when it is given."""
    return answer_of(status, body, {} if source is None else {"X-Fcon-Source": source})
