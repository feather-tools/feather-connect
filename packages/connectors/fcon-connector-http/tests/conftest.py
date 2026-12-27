"""Fixtures of the HTTP connector's inner tests: a `ctx` whose web client is a fake of the kit's (ADR 0040).

`FakeWeb` stands for `ctx.http`, the system boundary: each signed-in call is recorded as a
`Call`, and answered by the test's `answer` function, as the kit's client would: a `WebAnswer`,
or the `PassingAnswer` the kit raises for an answer that may pass (`busy`). `context` makes a
`FakeContext`; `answer_of` builds an answer. `ShopApi` is a small web API holding orders, for the
kit's contract checks.
"""

import json
import logging
from collections.abc import Callable, Generator, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import cast
from urllib.parse import parse_qsl, unquote, urlsplit

import pytest

from fcon_connector_http.settings import HttpSettings
from fcon_sdk.boundary.web import PassingAnswer, WebAnswer
from fcon_sdk.changes import Block, Change
from fcon_sdk.connectors import Context, Source
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.settings import Settings
from fcon_sdk.values import Position

BASE_URL = "https://shop.example.test/api"
NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)  # the tests' clock


@dataclass(frozen=True)
class Call:
    """One signed-in call a connector made: its method, address, headers and body."""

    method: str
    url: str
    headers: Mapping[str, str]
    body: bytes | None

    @property
    def target(self) -> str:
        """The address under the base address as it was sent, still escaped: `/orders?page=2`."""
        return self.url.removeprefix(BASE_URL)

    @property
    def path(self) -> str:
        """The path under the base address, decoded: `/orders`."""
        return unquote(urlsplit(self.target).path)

    @property
    def query(self) -> dict[str, str]:
        """The call's parameters, decoded."""
        return dict(parse_qsl(urlsplit(self.url).query, keep_blank_values=True))

    @property
    def json(self) -> dict[str, object]:
        """The body's JSON object."""
        return cast(dict[str, object], json.loads(self.body or b"{}"))


type AnswerCall = Callable[[Call], WebAnswer]


@dataclass
class FakeWeb:
    """The kit's web client as a connector sees it: records each signed-in call, answered by `answer`."""

    answer: AnswerCall
    calls: list[Call] = field(default_factory=list[Call])

    def signed_in(  # the kit's client's parts of a call
        self, method: str, url: str, *, headers: Mapping[str, str] | None = None, body: bytes | None = None
    ) -> WebAnswer:
        call = Call(method, url, dict(headers or {}), body)
        self.calls.append(call)
        return self.answer(call)


@dataclass
class FakeContext:
    """A connector's `ctx`: a side's settings, a logger named as the host names it, the clock, the fake web client."""

    settings: Settings | None
    http: FakeWeb
    log: logging.Logger = field(default_factory=lambda: logging.getLogger("fcon.flow.orders"))
    cancelled: bool = False

    def clock(self) -> datetime:
        return NOW

    @property
    def ctx(self) -> Context:
        """This context as a connector's call takes it."""
        return cast(Context, self)


type MakeContext = Callable[[AnswerCall], FakeContext]


def side(base_url: str = BASE_URL) -> HttpSettings:
    """A side's settings as the package's host has them: the base address only, the sign-in's fields kept from it."""
    others = frozenset(each.name for each in HttpSettings.setting_fields) - {"base_url"}
    resolved = HttpSettings.resolve(environment={"base_url": base_url}, worker_only=others).values
    assert isinstance(resolved, HttpSettings)
    return resolved


@pytest.fixture
def context() -> MakeContext:
    """Makes a `ctx` whose web API answers each call with the test's function."""
    return lambda answer: FakeContext(side(), FakeWeb(answer))


def answer_of(
    body: object = None, status: int = 200, headers: Mapping[str, str] | None = None, *, is_redirected: bool = False
) -> WebAnswer:
    """An answer with a JSON body (a text as it is), its headers in lower case as the kit gives them."""
    raw = body.encode() if isinstance(body, str) else json.dumps(body).encode()
    redirected_to = f"{BASE_URL}/elsewhere" if is_redirected else None
    return WebAnswer(status, {name.lower(): value for name, value in (headers or {}).items()}, raw, redirected_to)


def busy(call: Call, status: int = 503) -> PassingAnswer:
    """What the kit's client raises for an answer that may pass."""
    return PassingAnswer(status, None, f"{call.method} shop.example.test answered {status}")


@contextmanager
def refused_as(code: str) -> Generator[None]:
    """Expects the refusal of a declaration, by its code."""
    with pytest.raises(FlowCodeError) as refused:
        yield
    assert refused.value.code == code


def blocks_of(source: Source, ctx: FakeContext, pos: Position = None) -> list[Block]:
    """Every block of a read of the source from `pos`."""
    return list(source.read(ctx.ctx, pos))


def ids_of(blocks: Iterable[Block]) -> list[object]:
    """The ids of the records the blocks give, in order."""
    return [record["id"] for block in blocks for record in block.records]


def upsert(key: str, record: Mapping[str, object], *, piece: int = 0, **given: object) -> Change:
    """A change that sets the record `key`; `given` are the change's other parts."""
    change = Change(f"{key}#{piece}", "upsert", key, record, idem_key=f"idem-{key}-{piece}")
    return Change(**{**vars(change), **given})  # pyright: ignore[reportArgumentType]  # a test's own parts


def delete(key: str, **given: object) -> Change:
    """A change that deletes the record `key`."""
    change = Change(f"{key}#0", "delete", key, None, idem_key=f"idem-{key}-0")
    return Change(**{**vars(change), **given})  # pyright: ignore[reportArgumentType]  # a test's own parts
