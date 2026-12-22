"""Tests of `fcon publish <file> --env <name>` (package-registry, design decision 3; spec: A published version is kept).

The command reads the package file's manifest and lock with the flow library, so a bad file is
refused before a byte is sent; then it puts the file, streamed, to
`PUT /api/v1/packages/<package>/<version>` with its length and checksum, and prints what the
server kept. A small in-process server stands in for the API here; the server's own tests
publish for real, and the last tests here, marked, publish to the whole server. A refusal is the
server's problem and fix, exit code 2.
"""

import hashlib
import json
import secrets
import threading
import zipfile
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

import pytest
from registry_kit import (
    TIDY_DATES,
    a_package_file,
    a_zip_declaring_a_large_directory,
    a_zip_naming_a_member_in_broken_utf_8,
)

from fcon_cli import publishing
from fcon_server.users.rights import Role

TOKEN = "fcon_" + "t" * 43
type Fcon = Callable[..., tuple[int, str]]


class FakeApi(ThreadingHTTPServer):
    """An API answering every PUT with `status` and `answer`, recording each path, its headers and its body's hash."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.status = 200
        self.answer: dict[str, Any] = {}
        self.put: list[tuple[str, dict[str, str], str]] = []


class Handler(BaseHTTPRequestHandler):
    """Reads the body, records it, and answers as its server says."""

    def do_PUT(self) -> None:
        api = cast(FakeApi, self.server)
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        api.put.append((self.path, dict(self.headers.items()), hashlib.sha256(body).hexdigest()))
        content = json.dumps(api.answer).encode()
        self.send_response(api.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, format: str, *args: object) -> None:
        """Says nothing: the tests read what was recorded."""


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[FakeApi]:
    """The fake API as the environment "staging", the test's folder the current one."""
    server = FakeApi()
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FCON_ENV_STAGING_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("FCON_ENV_STAGING_TOKEN", TOKEN)
    yield server
    server.shutdown()
    server.server_close()


def published(checksum: str, *, already: bool = False, libraries: list[dict[str, str]] | None = None) -> dict[str, Any]:
    """The API's answer for shop-flows 1.3."""
    return {
        "package": "shop-flows",
        "version": "1.3",
        "checksum": checksum,
        "already": already,
        "libraries": libraries or [],
    }


def tidy_dates(source: str) -> dict[str, str]:
    return {"name": "tidy-dates", "version": "2.1", "filename": TIDY_DATES.wheel.filename, "source": source}


def test_the_file_is_put_at_its_package_and_version(api: FakeApi, fcon: Fcon, tmp_path: Path):
    file = a_package_file(tmp_path / "dist")
    api.answer = published(file.checksum)

    fcon("publish", "dist/shop-flows-1.3.fcon", "--env", "staging")

    [(path, headers, received)] = api.put
    assert (path, headers["X-Fcon-Checksum"], received) == (
        "/api/v1/packages/shop-flows/1.3",
        file.checksum,
        file.checksum,
    )


def test_the_file_is_put_with_its_length_and_the_token(api: FakeApi, fcon: Fcon, tmp_path: Path):
    file = a_package_file(tmp_path)
    api.answer = published(file.checksum)

    fcon("publish", str(file.path), "--env", "staging")

    [(_, headers, _)] = api.put
    assert (headers["Content-Length"], headers["Authorization"]) == (str(file.path.stat().st_size), f"Bearer {TOKEN}")


def test_publish_says_what_was_kept_and_each_library(api: FakeApi, fcon: Fcon, tmp_path: Path):
    file = a_package_file(tmp_path, libraries=[TIDY_DATES], bundled=True)
    api.answer = published(file.checksum, libraries=[tidy_dates("bundled")])

    code, output = fcon("publish", str(file.path), "--env", "staging")

    assert (code, output.splitlines()) == (
        0,
        [f"published shop-flows 1.3, checksum {file.checksum}", "  tidy-dates 2.1 (bundled)"],
    )


def test_publish_says_a_version_already_published(api: FakeApi, fcon: Fcon, tmp_path: Path):
    file = a_package_file(tmp_path)
    api.answer = published(file.checksum, already=True)

    code, output = fcon("publish", str(file.path), "--env", "staging")

    assert (code, output) == (0, f"shop-flows 1.3 is already published, checksum {file.checksum}\n")


def test_publish_answers_in_json_with_what_was_kept(api: FakeApi, fcon: Fcon, tmp_path: Path):
    file = a_package_file(tmp_path, libraries=[TIDY_DATES])
    api.answer = published(file.checksum, libraries=[tidy_dates("fetched")])

    code, output = fcon("publish", str(file.path), "--env", "staging", "--json")

    answer = json.loads(output)
    assert (code, answer["command"], answer["ok"]) == (0, "publish", True)
    assert {key: answer[key] for key in ("package", "version", "checksum", "already", "libraries")} == published(
        file.checksum, libraries=[tidy_dates("fetched")]
    )


def test_a_refusal_says_the_servers_problem_and_fix(api: FakeApi, fcon: Fcon, tmp_path: Path):
    file = a_package_file(tmp_path)
    api.status = 409
    api.answer = {
        "error": {
            "code": "publish-version",
            "message": "shop-flows 1.3 is already published with another checksum",
            "fix": "Raise the version in pyproject.toml, then build and publish again.",
        }
    }

    code, output = fcon("publish", str(file.path), "--env", "staging")

    assert (code, output.splitlines()) == (
        2,
        [
            "error: environment staging: shop-flows 1.3 is already published with another checksum [publish-version].",
            "  Raise the version in pyproject.toml, then build and publish again.",
        ],
    )


def with_manifest(path: Path, **changed: object) -> None:
    """Writes the package file at `path` again with its manifest's fields `changed`, as no fcon build would."""
    with zipfile.ZipFile(path) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    members["manifest.json"] = json.dumps(json.loads(members["manifest.json"]) | changed).encode()
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)


def test_a_file_whose_description_is_refused_is_not_sent(api: FakeApi, fcon: Fcon, tmp_path: Path):
    file = a_package_file(tmp_path)
    with_manifest(file.path, version="1.3 beta")

    code, output = fcon("publish", str(file.path), "--env", "staging", "--json")

    [finding] = json.loads(output)["findings"]
    assert (code, finding["code"], finding["where"], api.put) == (2, "publish-description", str(file.path), [])


def test_a_file_that_is_not_a_package_file_is_refused_naming_the_check(api: FakeApi, fcon: Fcon, tmp_path: Path):
    (tmp_path / "notes.fcon").write_text("not a zip")

    code, output = fcon("publish", "notes.fcon", "--env", "staging")

    assert (code, output.splitlines(), api.put) == (
        2,
        [
            "error: notes.fcon: notes.fcon is not a package file [publish-file].",
            "  Give the file fcon build wrote: dist/<package>-<version>.fcon",
        ],
        [],
    )


def test_a_file_declaring_a_directory_too_large_to_read_is_refused_before_it_is_opened(
    api: FakeApi, fcon: Fcon, tmp_path: Path
):
    (tmp_path / "large.fcon").write_bytes(a_zip_declaring_a_large_directory())

    code, output = fcon("publish", "large.fcon", "--env", "staging")

    assert (code, output.splitlines()[0], api.put) == (
        2,
        "error: large.fcon: the package file's list of entries is larger than 300,000 bytes [publish-file].",
        [],
    )


def test_a_zip_naming_a_member_in_broken_utf_8_is_not_a_package_file(api: FakeApi, fcon: Fcon, tmp_path: Path):
    (tmp_path / "broken.fcon").write_bytes(a_zip_naming_a_member_in_broken_utf_8())

    code, output = fcon("publish", "broken.fcon", "--env", "staging")

    assert (code, output.splitlines()[0], api.put) == (
        2,
        "error: broken.fcon: broken.fcon is not a package file [publish-file].",
        [],
    )


def test_a_file_that_is_not_there_is_refused(api: FakeApi, fcon: Fcon):
    code, output = fcon("publish", "dist/shop-flows-1.3.fcon", "--env", "staging")

    assert (code, output.splitlines()[0], api.put) == (
        2,
        (
            "error: dist/shop-flows-1.3.fcon: cannot read dist/shop-flows-1.3.fcon: No such file or directory "
            "[file-unreadable]."
        ),
        [],
    )


def test_a_folder_is_not_a_package_file(api: FakeApi, fcon: Fcon, tmp_path: Path):
    (tmp_path / "dist").mkdir()

    code, output = fcon("publish", "dist", "--env", "staging", "--json")

    assert (code, json.loads(output)["findings"][0]["code"]) == (2, "file-unreadable")


@pytest.mark.parametrize(
    "answer",
    [
        {"package": "shop-flows"},
        {"package": "shop-flows", "version": "1.3", "checksum": "c", "already": False, "libraries": ["a library"]},
        {"package": "shop-flows", "version": "1.3", "checksum": "c", "already": False, "libraries": 5},
    ],
    ids=["missing-key", "library-not-an-object", "libraries-not-a-list"],
)
def test_an_answer_of_another_shape_is_unexpected(api: FakeApi, fcon: Fcon, tmp_path: Path, answer: dict[str, Any]):
    file = a_package_file(tmp_path)
    api.answer = answer

    code, output = fcon("publish", str(file.path), "--env", "staging", "--json")

    assert (code, json.loads(output)["findings"][0]["code"]) == (2, "unexpected-answer")


def test_publish_waits_up_to_15_minutes_for_the_answer(
    api: FakeApi, fcon: Fcon, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    file = a_package_file(tmp_path)
    waited: list[float] = []

    def put_file(*_args: object, timeout_s: float) -> dict[str, object]:
        waited.append(timeout_s)
        return published(file.checksum)

    monkeypatch.setattr(publishing, "put_file", put_file)

    fcon("publish", str(file.path), "--env", "staging")

    assert waited == [900]


# -- against the real server ---------------------------------------------------------


@pytest.fixture
def staging(serve: Callable[..., str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Starts the whole server as "staging", the test's folder the current one."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FCON_ENV_STAGING_URL", serve())


@pytest.mark.database
def test_a_publishing_token_publishes_a_bundled_file(
    staging: None, make_token: Callable[..., str], fcon: Fcon, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    package = f"shop-{secrets.token_hex(3)}"
    file = a_package_file(tmp_path, package=package, libraries=[TIDY_DATES], bundled=True)
    monkeypatch.setenv("FCON_ENV_STAGING_TOKEN", make_token(Role.OPERATOR, may_only_publish=True))

    code, output = fcon("publish", str(file.path), "--env", "staging")

    first, library = output.splitlines()
    assert (code, first, library.startswith("  tidy-dates 2.1 (")) == (
        0,
        f"published {package} 1.3, checksum {file.checksum}",
        True,
    )


@pytest.mark.database
def test_a_viewers_token_is_refused_saying_publishing_needs_an_operator(
    staging: None, make_token: Callable[..., str], fcon: Fcon, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    file = a_package_file(tmp_path, package=f"shop-{secrets.token_hex(3)}")
    monkeypatch.setenv("FCON_ENV_STAGING_TOKEN", make_token(Role.VIEWER))

    code, output = fcon("publish", str(file.path), "--env", "staging")

    assert (code, output.splitlines()[0]) == (
        2,
        "error: environment staging: only an operator or above may publish package versions [not-allowed].",
    )
