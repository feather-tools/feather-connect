"""Fetching a library's wheel from the package indexes (package-registry, design decision 5).

Spec: Libraries come only from the environment's package indexes.

Each index's simple API is asked in order, PEP 691 JSON first, PEP 503 HTML otherwise; the file
is the one with the lock's file name, and the index's address for it is the one fetched, never
the lock's. Over HTTPS, or plain HTTP to this machine only; no redirect followed; a timeout on
every call. The indexes here are `http.server` threads on 127.0.0.1: no network.
"""

import base64
import hashlib
import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from fcon_sdk.package_file import LockedWheel
from fcon_server.registry.indexes import (
    PYPI,
    Fetching,
    IndexUnreachableError,
    NotOnAnyIndexError,
    OtherContentsError,
    PackageIndex,
    download,
    find_wheel,
    index_opener,
    is_allowed_address,
    project_name,
)

WHEEL = b"the bytes of tidy-dates 2.1's wheel"
FILENAME = "tidy_dates-2.1-py3-none-any.whl"
LOCKED = LockedWheel(FILENAME, hashlib.sha256(WHEEL).hexdigest(), "https://elsewhere.invalid/tidy.whl", None)
JSON_TYPE = "application/vnd.pypi.simple.v1+json"


@dataclass
class Answer:
    status: int
    content_type: str = "text/plain"
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict[str, str])


@dataclass
class Index:
    """A package index on 127.0.0.1: its answers by path, and every request it was asked, with its authorization."""

    answers: dict[str, Answer]
    asked: list[tuple[str, str | None]] = field(default_factory=list[tuple[str, str | None]])
    port: int = 0

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/simple/"


def serve(index: Index) -> Iterator[Index]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            index.asked.append((self.path, self.headers.get("authorization")))
            answer = index.answers.get(self.path, Answer(404))
            self.send_response(answer.status)
            self.send_header("content-type", answer.content_type)
            for name, value in answer.headers.items():
                self.send_header(name, value)
            self.send_header("content-length", str(len(answer.body)))
            self.end_headers()
            self.wfile.write(answer.body)

        def log_message(self, format: str, *args: object) -> None:
            """Quiet."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    index.port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        yield index
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def team_index() -> Iterator[Index]:
    yield from serve(Index({}))


@pytest.fixture
def other_index() -> Iterator[Index]:
    yield from serve(Index({}))


FETCHING = Fetching(index_opener(proxies={}), timeout_s=5)


def json_page(files: list[dict[str, object]]) -> Answer:
    return Answer(200, JSON_TYPE, json.dumps({"meta": {"api-version": "1.1"}, "files": files}).encode())


def listed(url: str, sha256: str = LOCKED.sha256) -> dict[str, object]:
    return {"filename": FILENAME, "url": url, "hashes": {"sha256": sha256}}


def offer(index: Index, page: Answer | None = None) -> None:
    index.answers["/simple/tidy-dates/"] = page or json_page([listed("/files/tidy.whl")])
    index.answers["/files/tidy.whl"] = Answer(200, "application/octet-stream", WHEEL)


def fetched(indexes: list[PackageIndex]) -> bytes:
    return b"".join(download(find_wheel(indexes, "tidy-dates", LOCKED, FETCHING), FETCHING))


def test_the_wheel_is_fetched_from_the_address_the_index_gives(team_index: Index):
    offer(team_index)

    assert fetched([PackageIndex(team_index.url)]) == WHEEL


def test_the_locks_own_address_is_never_asked(team_index: Index):
    offer(team_index)

    fetched([PackageIndex(team_index.url)])

    assert [path for path, _ in team_index.asked] == ["/simple/tidy-dates/", "/files/tidy.whl"]


def test_an_html_page_is_read_when_the_index_gives_no_json(team_index: Index):
    page = f'<html><body><a href="../../files/tidy.whl#sha256={LOCKED.sha256}">{FILENAME}</a></body></html>'
    offer(team_index, Answer(200, "text/html", page.encode()))

    assert fetched([PackageIndex(team_index.url)]) == WHEEL


def test_an_html_link_with_no_hash_is_taken_by_its_name(team_index: Index):
    page = f'<a href="/files/tidy.whl">{FILENAME}</a><a>no address</a><a href="/files/other.whl">other.whl</a>'
    offer(team_index, Answer(200, "text/html", page.encode()))

    assert fetched([PackageIndex(team_index.url)]) == WHEEL


def test_a_library_listed_with_another_hash_is_refused(team_index: Index):
    offer(team_index, json_page([listed("/files/tidy.whl", sha256="0" * 64)]))

    with pytest.raises(OtherContentsError, match="tidy-dates"):
        find_wheel([PackageIndex(team_index.url)], "tidy-dates", LOCKED, FETCHING)


def test_the_indexes_are_asked_in_their_order(team_index: Index, other_index: Index):
    offer(other_index)

    assert fetched([PackageIndex(team_index.url), PackageIndex(other_index.url)]) == WHEEL


def test_an_index_whose_page_lists_other_files_is_passed_over(team_index: Index, other_index: Index):
    offer(team_index, json_page([{"filename": "tidy_dates-2.0-py3-none-any.whl", "url": "/x.whl", "hashes": {}}]))
    offer(other_index)

    assert fetched([PackageIndex(team_index.url), PackageIndex(other_index.url)]) == WHEEL


def test_a_wheel_on_no_index_is_refused_naming_its_file(team_index: Index):
    with pytest.raises(NotOnAnyIndexError, match=FILENAME):
        find_wheel([PackageIndex(team_index.url)], "tidy-dates", LOCKED, FETCHING)


def test_an_unreachable_index_is_refused_naming_its_address(free_port: int):
    url = f"http://127.0.0.1:{free_port}/simple/"

    with pytest.raises(IndexUnreachableError, match=f"the package index {url} could not be reached"):
        find_wheel([PackageIndex(url, "ci", "hunter2")], "tidy-dates", LOCKED, FETCHING)


def test_an_unreachable_index_never_shows_its_password(free_port: int):
    url = f"http://127.0.0.1:{free_port}/simple/"

    with pytest.raises(IndexUnreachableError) as refused:
        find_wheel([PackageIndex(url, "ci", "hunter2")], "tidy-dates", LOCKED, FETCHING)

    assert "hunter2" not in str(refused.value)


def test_an_index_that_never_answers_times_out(silent_port: int):
    url = f"http://127.0.0.1:{silent_port}/simple/"

    with pytest.raises(IndexUnreachableError, match="timed out"):
        find_wheel([PackageIndex(url)], "tidy-dates", LOCKED, Fetching(index_opener(proxies={}), timeout_s=0.2))


def test_an_index_answering_with_an_error_is_unreachable(team_index: Index):
    team_index.answers["/simple/tidy-dates/"] = Answer(503)

    with pytest.raises(IndexUnreachableError, match="503"):
        find_wheel([PackageIndex(team_index.url)], "tidy-dates", LOCKED, FETCHING)


def test_a_redirect_is_not_followed(team_index: Index, other_index: Index):
    offer(other_index)
    team_index.answers["/simple/tidy-dates/"] = Answer(302, headers={"location": other_index.url + "tidy-dates/"})

    with pytest.raises(IndexUnreachableError, match="302"):
        find_wheel([PackageIndex(team_index.url)], "tidy-dates", LOCKED, FETCHING)

    assert other_index.asked == []


def test_a_page_that_is_not_the_simple_api_is_unreachable(team_index: Index):
    team_index.answers["/simple/tidy-dates/"] = Answer(200, JSON_TYPE, b"{not json")

    with pytest.raises(IndexUnreachableError, match="not a package index's page"):
        find_wheel([PackageIndex(team_index.url)], "tidy-dates", LOCKED, FETCHING)


def test_a_json_page_without_a_list_of_files_lists_none(team_index: Index):
    team_index.answers["/simple/tidy-dates/"] = Answer(200, JSON_TYPE, b'{"files": "none", "x": [1]}')

    with pytest.raises(NotOnAnyIndexError):
        find_wheel([PackageIndex(team_index.url)], "tidy-dates", LOCKED, FETCHING)


def test_a_json_page_skips_files_it_cannot_read(team_index: Index):
    offer(team_index, json_page([{"filename": FILENAME}, {"filename": 1, "url": "/x"}, listed("/files/tidy.whl")]))

    assert fetched([PackageIndex(team_index.url)]) == WHEEL


def test_a_page_over_its_cap_is_unreachable(team_index: Index):
    offer(team_index)

    with pytest.raises(IndexUnreachableError, match="more than 10 bytes"):
        find_wheel(
            [PackageIndex(team_index.url)],
            "tidy-dates",
            LOCKED,
            Fetching(index_opener(proxies={}), timeout_s=5, most_page_bytes=10),
        )


def test_the_index_is_sent_its_username_and_password(team_index: Index):
    offer(team_index)

    fetched([PackageIndex(team_index.url, "ci", "hunter2")])

    expected = "Basic " + base64.b64encode(b"ci:hunter2").decode()
    assert [authorization for _, authorization in team_index.asked] == [expected, expected]


def test_a_file_on_another_host_is_fetched_without_the_password(team_index: Index, other_index: Index):
    other_index.answers["/files/tidy.whl"] = Answer(200, "application/octet-stream", WHEEL)
    offer(team_index, json_page([listed(f"http://localhost:{other_index.port}/files/tidy.whl")]))

    assert fetched([PackageIndex(team_index.url, "ci", "hunter2")]) == WHEEL
    assert other_index.asked == [("/files/tidy.whl", None)]


def test_a_file_offered_over_plain_http_elsewhere_is_refused(team_index: Index):
    offer(team_index, json_page([listed("http://files.example.com/tidy.whl")]))

    with pytest.raises(IndexUnreachableError, match="not over HTTPS"):
        find_wheel([PackageIndex(team_index.url)], "tidy-dates", LOCKED, FETCHING)


def test_a_file_the_index_cannot_give_is_unreachable(team_index: Index):
    offer(team_index)
    del team_index.answers["/files/tidy.whl"]

    with pytest.raises(IndexUnreachableError, match="404"):
        fetched([PackageIndex(team_index.url)])


def test_an_index_over_plain_http_elsewhere_is_never_asked():
    with pytest.raises(IndexUnreachableError, match="not over HTTPS"):
        find_wheel([PackageIndex("http://index.example.com/simple/")], "tidy-dates", LOCKED, FETCHING)


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://pypi.org/simple/", True),
        ("http://127.0.0.1:8000/simple/", True),
        ("http://[::1]:8000/simple/", True),
        ("http://localhost/simple/", True),
        ("http://index.example.com/simple/", False),
        ("ftp://index.example.com/simple/", False),
    ],
    ids=["https", "loopback-v4", "loopback-v6", "localhost", "plain-http", "ftp"],
)
def test_an_index_is_reached_over_https_or_on_this_machine(url: str, allowed: bool):
    assert is_allowed_address(url) is allowed


@pytest.mark.parametrize(
    ("name", "normal"), [("Tidy_Dates", "tidy-dates"), ("tidy.dates", "tidy-dates"), ("a--b", "a-b")]
)
def test_a_library_is_asked_for_by_its_normalised_name(name: str, normal: str):
    assert project_name(name) == normal


def test_pypi_is_the_index_with_none_listed():
    assert PYPI == PackageIndex("https://pypi.org/simple/")


def test_an_index_never_shows_its_password_in_its_repr():
    assert "hunter2" not in repr(PackageIndex("https://x.example.com/simple/", "ci", "hunter2"))
