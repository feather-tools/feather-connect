"""Fetching a library's wheel from the tenant's package indexes (package-registry, design decision 5).

The publish service asks each index's simple repository API in order, PEP 691 JSON first and
PEP 503 HTML otherwise, for the library's page, and takes the file whose name is the lock's; its
download address is the one the index gives (resolved against the page's), never the lock's own,
so an index can't be bypassed (#64 round 1). A file the index lists with another SHA-256 is
refused; the bytes fetched are hashed again by the storage before they are kept. Only HTTPS, or
plain HTTP to this machine's loopback addresses for a test or the acceptance suite; no redirect
is followed; every call has a timeout and every answer a size cap. A library's page is asked
for by its normalised name (PEP 503), and only when that gives a page on the index's own scheme,
host and port, under its path. Before a page or a file is asked, its host is resolved, and one
with any private, loopback, link-local or reserved address is refused, so an index can't point
the server at its own network; an index on this machine's loopback is exempt, for tests. The
index's username and password go only to the index's own host, and are never logged or shown.
Standard library `urllib` only; the opener and the resolver are passed in, so a test serves an
index on 127.0.0.1.
"""

import base64
import http.client
import ipaddress
import json
import re
import socket
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from email.message import Message
from html.parser import HTMLParser
from http.client import HTTPMessage
from typing import IO, Protocol, Self, cast
from urllib.parse import urljoin, urlsplit

from fcon_sdk.package_file import LockedWheel

TIMEOUT_S = 60.0  # seconds, for each call to an index (security-baseline: timeouts on every call)
MOST_PAGE_BYTES = 64_000_000  # a library's page: PyPI's largest run to tens of MB
READ_BYTES = 1 << 20  # a wheel is read and stored 1 MB at a time
JSON_PAGE = "application/vnd.pypi.simple.v1+json"  # PEP 691
_ACCEPT = f"{JSON_PAGE}, application/vnd.pypi.simple.v1+html;q=0.2, text/html;q=0.1"
_LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost"})
_NOT_NORMAL = re.compile(r"[-_.]+")  # PEP 503's normalised name
_SHA256_FRAGMENT = re.compile(r"(?:^|&)sha256=([0-9a-f]{64})(?:&|$)")
_UNREACHABLE = (urllib.error.URLError, OSError, http.client.HTTPException)  # HTTPError and timeouts among them


@dataclass(frozen=True)
class PackageIndex:
    """A package index: its simple API's address, and the username and password it takes, if any."""

    url: str
    username: str | None = None
    password: str | None = field(default=None, repr=False)


PYPI = PackageIndex("https://pypi.org/simple/")  # the index when none is listed (design decision 6)


class IndexUnreachableError(Exception):
    """A package index could not be reached, or answered with an error: named by its address, never its password."""

    def __init__(self, url: str, why: str) -> None:
        super().__init__(f"the package index {url} could not be reached: {why}")
        self.url = url


class NotOnAnyIndexError(Exception):
    """No package index lists the lock's file of the library."""

    def __init__(self, library: str, filename: str) -> None:
        super().__init__(f"no package index has {filename} of {library}")
        self.library = library
        self.filename = filename


class OtherContentsError(Exception):
    """An index lists the lock's file with another SHA-256: the library is not the one the lock pins."""

    def __init__(self, library: str, filename: str, url: str) -> None:
        super().__init__(f"the package index {url} gives {filename} of {library} another hash than its lock gives")
        self.library = library
        self.filename = filename


class Answer(Protocol):
    """An index's answer, as `urllib` gives it: its headers and its body, read in parts, closed after use."""

    @property
    def headers(self) -> Message:
        """The answer's headers."""
        ...

    def read(self, size: int) -> bytes:
        """At most `size` more bytes of the body; empty at its end."""
        ...

    def __enter__(self) -> Self:
        """The answer, to be closed when the block ends."""
        ...

    def __exit__(self, *exc: object) -> None:
        """Closes the answer."""
        ...


type Opener = Callable[[urllib.request.Request, float], Answer]
type Resolver = Callable[[str], Iterable[str]]


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Follows no redirect: urllib then raises the 3xx answer as an `HTTPError`."""

    def redirect_request(  # noqa: PLR0913  # urllib's signature
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> None:
        """No new request for any redirect."""
        return


def index_opener(proxies: dict[str, str] | None = None) -> Opener:
    """The opener the product asks indexes with: urllib's, following no redirect.

    `proxies` are urllib's (the environment's when None); a test gives none, to reach 127.0.0.1.
    """
    director = urllib.request.build_opener(urllib.request.ProxyHandler(proxies), _NoRedirects)

    def open_(request: urllib.request.Request, timeout_s: float) -> Answer:
        """Sends `request`, waiting at most `timeout_s` for each step."""
        return cast(Answer, director.open(request, timeout=timeout_s))

    return open_


def resolve_host(host: str) -> tuple[str, ...]:
    """The addresses `host` resolves to, as the system's resolver gives them; raises `OSError` when it gives none."""
    return tuple(str(info[4][0]) for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM))


def through_a_proxy(url: str) -> bool:
    """Whether `url` is reached through the proxy the environment names (`HTTPS_PROXY` and the like)."""
    host = urlsplit(url).hostname or ""
    return urlsplit(url).scheme in urllib.request.getproxies() and not urllib.request.proxy_bypass(host)


@dataclass(frozen=True)
class Fetching:
    """How indexes are asked: the opener, the timeout of each call, the cap on a library's page, and the resolver."""

    opener: Opener
    timeout_s: float = TIMEOUT_S
    most_page_bytes: int = MOST_PAGE_BYTES
    resolve: Resolver = resolve_host
    proxied: Callable[[str], bool] = through_a_proxy


@dataclass(frozen=True)
class FoundWheel:
    """A wheel an index lists: the index, and the address it gives for the file."""

    index: PackageIndex
    url: str


@dataclass(frozen=True)
class _Listed:
    """One file a library's page lists: its name, its address, and its SHA-256 when the page gives one."""

    filename: str
    url: str
    sha256: str | None


def is_allowed_address(url: str) -> bool:
    """Whether `url` may be asked: HTTPS anywhere, or plain HTTP to this machine's loopback addresses."""
    parts = urlsplit(url)
    return parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in _LOOPBACK)


def is_public_address(address: str) -> bool:
    """Whether the IP `address` is on the public internet: not private, loopback, link-local, reserved or the like.

    An IPv6 address carrying an IPv4 one is judged by the IPv4 one; a zone (`%eth0`) is ignored.
    """
    found = ipaddress.ip_address(address.partition("%")[0])
    if isinstance(found, ipaddress.IPv6Address) and found.ipv4_mapped is not None:
        found = found.ipv4_mapped
    return found.is_global and not found.is_multicast


def _check_public(url: str, index: PackageIndex, fetching: Fetching) -> None:
    """Refuses `url` when its host resolves to an address off the public internet, unless it is the index's own.

    The index's own host is the one an administrator listed, so it may be on a private network (a
    company's index), and an index on this machine is a test's; any other host a page sends the
    server to must be public. Behind a proxy no
    host is resolved here: the proxy reaches it, and the operator's proxy decides where it may go.
    Raises `IndexUnreachableError`, naming the index, for such a host, and `OSError` for one that
    does not resolve, which the caller reports as it reports the index out of reach.
    """
    host = urlsplit(url).hostname or ""
    index_host = urlsplit(index.url).hostname
    if host == index_host or index_host in _LOOPBACK or fetching.proxied(url):
        return
    addresses = tuple(fetching.resolve(host))
    if not addresses or not all(is_public_address(each) for each in addresses):
        raise IndexUnreachableError(index.url, f"{host} is on a private or reserved network")


def project_name(library: str) -> str:
    """The library's name as an index's address takes it (PEP 503): lower case, runs of `-_.` as one `-`."""
    return _NOT_NORMAL.sub("-", library).lower()


def _request(url: str, index: PackageIndex, accept: str) -> urllib.request.Request:
    """A GET of `url`, with the index's username and password only when `url` is on the index's own host."""
    headers = {"Accept": accept, "User-Agent": "fcon-registry"}
    if index.username is not None and urlsplit(url)[:2] == urlsplit(index.url)[:2]:
        pair = f"{index.username}:{index.password or ''}".encode()
        headers["Authorization"] = "Basic " + base64.b64encode(pair).decode()
    return urllib.request.Request(url, headers=headers)  # noqa: S310  # only https or loopback http: is_allowed_address


def _unreachable(url: str, err: BaseException) -> IndexUnreachableError:
    """The refusal naming the index at `url` and, in a few words, what went wrong: an HTTP status, a timeout, a reason.

    An HTTP error's answer is closed here, as nothing reads it.
    """
    if isinstance(err, urllib.error.HTTPError):
        err.close()
        return IndexUnreachableError(url, f"it answered {err.code}")
    reason = err.reason if isinstance(err, urllib.error.URLError) else err
    if isinstance(reason, TimeoutError):
        return IndexUnreachableError(url, "it timed out")
    return IndexUnreachableError(url, str(reason) or type(reason).__name__)


class _Links(HTMLParser):
    """The links of a PEP 503 page: each anchor's text and address."""

    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._text = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Starts an anchor with an address."""
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._text = ""

    def handle_data(self, data: str) -> None:
        """Gathers an anchor's text."""
        self._text += data

    def handle_endtag(self, tag: str) -> None:
        """Ends an anchor, keeping it when it had an address."""
        if tag != "a":
            return
        if self._href is not None:
            self.links.append((self._text.strip(), self._href))
        self._href = None


def _from_html(body: bytes, page_url: str) -> list[_Listed]:
    """The files a PEP 503 page lists: an anchor's text is its name, `#sha256=` in its address its hash."""
    parser = _Links()
    parser.feed(body.decode("utf-8", errors="replace"))
    listed: list[_Listed] = []
    for text, href in parser.links:
        address, _, fragment = href.partition("#")
        found = _SHA256_FRAGMENT.search(fragment)
        listed.append(_Listed(text, urljoin(page_url, address), found[1] if found else None))
    return listed


def _from_json(body: bytes, page_url: str, index: PackageIndex) -> list[_Listed]:
    """The files a PEP 691 page lists; one without a name or address is passed over.

    Raises `IndexUnreachableError` when the page is not JSON.
    """
    try:
        page: object = json.loads(body)
    except ValueError:
        raise IndexUnreachableError(
            index.url, "it answered with something that is not a package index's page"
        ) from None
    files = cast(dict[str, object], page).get("files") if isinstance(page, dict) else None
    listed: list[_Listed] = []
    for each in cast(list[object], files) if isinstance(files, list) else []:
        item = cast(dict[str, object], each) if isinstance(each, dict) else {}
        filename, url, hashes = item.get("filename"), item.get("url"), item.get("hashes")
        if not isinstance(filename, str) or not isinstance(url, str):
            continue
        sha256 = cast(dict[str, object], hashes).get("sha256") if isinstance(hashes, dict) else None
        listed.append(_Listed(filename, urljoin(page_url, url), sha256 if isinstance(sha256, str) else None))
    return listed


def _read_capped(answer: Answer, most_bytes: int, url: str) -> bytes:
    """The answer's whole body; raises `IndexUnreachableError` once it passes `most_bytes`, read no further."""
    body = answer.read(most_bytes + 1)
    if len(body) > most_bytes:
        raise IndexUnreachableError(url, f"its page has more than {most_bytes} bytes")
    return body


def _page_url(index: PackageIndex, library: str) -> str:
    """The address of the library's page on the index, by its normalised name (PEP 503).

    Raises `IndexUnreachableError` when that address is not on the index's scheme, host and port,
    under its path: a name the lock check let through can still never send the index's password elsewhere.
    """
    base = index.url if index.url.endswith("/") else index.url + "/"
    page_url = urljoin(base, project_name(library) + "/")
    page, root = urlsplit(page_url), urlsplit(base)
    if page[:2] != root[:2] or not page.path.startswith(root.path) or page.query or page.fragment:
        raise IndexUnreachableError(index.url, f"the library's name {library} would lead to a page outside it")
    return page_url


def _listed_files(index: PackageIndex, library: str, fetching: Fetching) -> list[_Listed]:
    """The files the index lists for `library`; none when it has no page for it (404).

    Raises `IndexUnreachableError` when it can't be reached, answers another error, or its address
    is not allowed.
    """
    if not is_allowed_address(index.url):
        raise IndexUnreachableError(index.url, "its address is not over HTTPS")
    page_url = _page_url(index, library)
    try:
        _check_public(page_url, index, fetching)
        with fetching.opener(_request(page_url, index, _ACCEPT), fetching.timeout_s) as answer:
            body = _read_capped(answer, fetching.most_page_bytes, index.url)
            content_type = answer.headers.get_content_type()
    except urllib.error.HTTPError as err:
        if err.code == 404:
            err.close()
            return []
        raise _unreachable(index.url, err) from None
    except _UNREACHABLE as err:
        raise _unreachable(index.url, err) from None
    if content_type == JSON_PAGE:
        return _from_json(body, page_url, index)
    return _from_html(body, page_url)


def find_wheel(indexes: Sequence[PackageIndex], library: str, wheel: LockedWheel, fetching: Fetching) -> FoundWheel:
    """The first index, in order, that lists the lock's file of `library`, and the address it gives for it.

    Raises `IndexUnreachableError` for an index that can't be reached, `OtherContentsError` when the
    index lists the file with another SHA-256, and `NotOnAnyIndexError` when none lists it.
    """
    for index in indexes:
        for listed in _listed_files(index, library, fetching):
            if listed.filename != wheel.filename:
                continue
            if listed.sha256 is not None and listed.sha256 != wheel.sha256:
                raise OtherContentsError(library, wheel.filename, index.url)
            if not is_allowed_address(listed.url):
                raise IndexUnreachableError(index.url, f"it gives an address for {wheel.filename} not over HTTPS")
            return FoundWheel(index, listed.url)
    raise NotOnAnyIndexError(library, wheel.filename)


def download(found: FoundWheel, fetching: Fetching) -> Iterator[bytes]:
    """The wheel's bytes, read from the address its index gave, `READ_BYTES` at a time.

    The caller caps and hashes them as it stores them. Raises `IndexUnreachableError`, naming the
    index, when the file can't be fetched.
    """
    try:
        _check_public(found.url, found.index, fetching)
        with fetching.opener(_request(found.url, found.index, "*/*"), fetching.timeout_s) as answer:
            while chunk := answer.read(READ_BYTES):
                yield chunk
    except _UNREACHABLE as err:
        raise _unreachable(found.index.url, err) from None
