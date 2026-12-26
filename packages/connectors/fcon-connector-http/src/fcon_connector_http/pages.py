"""How the pages of a list follow: by a number, an offset, a cursor, a link, or a function of the flow's (design decision 5).

Each way is a small object: `start` gives the call for the first page, `next` the call for the
page after an answer, or None after the last. A page not full (fewer records than `size`) is the
last of a list paged by number or offset, so `size` is the number the API really gives. The read
(`reading`) makes the calls, and stops one that has been made before: `again` says what came back.
"""

from collections.abc import Callable, Mapping
from dataclasses import KW_ONLY, dataclass
from typing import ClassVar, Protocol, cast
from urllib.parse import urljoin

from fcon_connector_http.answers import MISSING, Answer, next_link, value_at
from fcon_connector_http.calls import Request
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.values import is_count

type NextRequest = Callable[[Request, Answer], Request | None]


class Pages(Protocol):
    """A way the pages of a list follow.

    `again` names what came back when it asks for a page the read has already had. `finds_all` says
    the flow's own function decides which page is the last, whatever the answer itself says.
    """

    again: ClassVar[str]
    finds_all: ClassVar[bool]

    def start(self, request: Request) -> Request:
        """The call for the first page, from the one for the list."""
        ...

    def next(self, request: Request, answer: Answer) -> Request | None:
        """The call for the page after `answer`, which answered `request`; None after the last."""
        ...


@dataclass(frozen=True)
class _Way:
    """What the ways share: the first page is the list's own call."""

    again: ClassVar[str] = "the same page"
    finds_all: ClassVar[bool] = False

    def start(self, request: Request) -> Request:
        """The call for the first page: the list's own."""
        return request


@dataclass(frozen=True)
class OnePage(_Way):
    """A list whose flow names no way its pages follow: it is one page."""

    def next(self, request: Request, answer: Answer) -> Request | None:
        """No other page."""
        return None


def _sized(size: int, size_param: str | None) -> Mapping[str, object]:
    """The parameter that asks for pages of `size`, when the API takes one."""
    return {} if size_param is None else {size_param: size}


def _checked_size(size: object) -> None:
    """Refuses a page size that is not a whole number from 1 up."""
    if not is_count(size, least=1):
        raise FlowCodeError(
            "bad-page-size",
            "pages",
            f"a page size of {size!r} is not a whole number from 1 up",
            "Give the records the API puts on a full page, such as size=100.",
        )


@dataclass(frozen=True)
class PageNumber(_Way):
    """Pages asked for by their number in `param`, `size` records on a full one, the first one numbered `first`.

    `size_param`, when the API takes one, is the parameter `size` is sent in.
    """

    param: str
    _: KW_ONLY
    size: int
    size_param: str | None = None
    first: int = 1

    def __post_init__(self) -> None:
        _checked_size(self.size)

    def start(self, request: Request) -> Request:
        """The first page, by its number."""
        return request.with_params(**{self.param: self.first}, **_sized(self.size, self.size_param))

    def next(self, request: Request, answer: Answer) -> Request | None:
        """The page of the next number, after a full one."""
        if len(answer.records) < self.size:
            return None
        return request.with_params(**{self.param: cast(int, request.params[self.param]) + 1})


@dataclass(frozen=True)
class Offset(_Way):
    """Pages asked for by how many records to pass over, in `param`, `size` records on a full one.

    `size_param`, when the API takes one, is the parameter `size` is sent in.
    """

    param: str
    _: KW_ONLY
    size: int
    size_param: str | None = None

    def __post_init__(self) -> None:
        _checked_size(self.size)

    def start(self, request: Request) -> Request:
        """The first page: no record passed over."""
        return request.with_params(**{self.param: 0}, **_sized(self.size, self.size_param))

    def next(self, request: Request, answer: Answer) -> Request | None:
        """The page after the records had so far, after a full one."""
        if len(answer.records) < self.size:
            return None
        return request.with_params(**{self.param: cast(int, request.params[self.param]) + len(answer.records)})


@dataclass(frozen=True)
class CursorIn(_Way):
    """Pages asked for by the cursor each answer holds at the dotted place `at`, sent in `param`; none there ends the list."""

    at: str
    param: str

    again: ClassVar[str] = "the cursor"

    def next(self, request: Request, answer: Answer) -> Request | None:
        """The page of the answer's cursor."""
        cursor = value_at(answer.body, self.at)
        if cursor is MISSING or cursor in (None, "") or cursor is False:
            return None
        return request.with_params(**{self.param: cursor})


@dataclass(frozen=True)
class NextLink(_Way):
    """Pages found by the link each answer gives to the next: at the dotted place `at`, or in the `Link` header."""

    at: str | None = None

    again: ClassVar[str] = "the link"

    def next(self, request: Request, answer: Answer) -> Request | None:
        """The page the answer links to, a link without an address taken from where the answer was."""
        link = next_link(answer.headers) if self.at is None else value_at(answer.body, self.at)
        return Request(urljoin(request.address, link)) if isinstance(link, str) and link else None


@dataclass(frozen=True)
class OwnPages(_Way):
    """Pages a function of the flow's own finds: given a call and its answer, it gives the next call, or None."""

    function: NextRequest

    finds_all: ClassVar[bool] = True

    def next(self, request: Request, answer: Answer) -> Request | None:
        """What the flow's function gives; raises `FlowCodeError` for something that is no call."""
        following = cast(object, self.function(request, answer))  # the flow's code may not be type-checked
        if following is None or isinstance(following, Request):
            return following
        raise FlowCodeError(
            "next-not-a-request",
            "pages",
            f"the flow's function gave a {type(following).__name__}, not the next request",
            "Give request.with_params(...), Request(url, params), or None after the last page.",
        )


def checked_pages(pages: Pages | NextRequest | None) -> Pages:
    """The way the flow names its pages follow; raises `FlowCodeError` for something that is no way."""
    if pages is None:
        return OnePage()
    if isinstance(pages, _Way):
        return pages  # pyright: ignore[reportReturnType]  # every way in this file has `next`
    if callable(pages):
        return OwnPages(pages)
    raise FlowCodeError(
        "bad-pages",
        "pages",
        f"{pages!r} is no way pages follow",
        "Give PageNumber(...), Offset(...), CursorIn(...), NextLink(...), or a function (request, answer) -> request.",
    )
