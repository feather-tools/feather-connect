"""What the registry's tests build, imported by name (pytest's `pythonpath`).

`Index` and `serve`: a package index on 127.0.0.1, an `http.server` thread answering each path
as the test says, noting every request and its authorization: no network. `a_package_file`: a
package file, "shop-flows" unless told, written with `fcon_sdk.package_file`, its lock pinning the
libraries given and, when told, carrying them. `Library`: a library's wheel, with the lock's
view of it. `FailingBody`: a body that raises once it is read. `a_zip_declaring_a_large_directory`
and `a_zip_naming_a_member_in_broken_utf_8`: zips no writer makes, built by hand.
"""

import hashlib
import io
import json
import struct
import threading
import zipfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fcon_sdk.package_file import LockedWheel, Manifest, write_package_file

JSON_TYPE = "application/vnd.pypi.simple.v1+json"
ELSEWHERE = "https://elsewhere.invalid/files/"  # the lock's own addresses, which nothing may ask


@dataclass
class Answer:
    """An index's answer to one path."""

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
        """The index's simple API."""
        return f"http://127.0.0.1:{self.port}/simple/"

    def offer(self, library: Library, body: bytes | None = None, *, listed_sha256: str | None = None) -> None:
        """Lists the library's wheel on its JSON page, with a hash, and serves it, or `body` in its place."""
        project = library.name.lower().replace("_", "-")
        listed: dict[str, object] = {"filename": library.wheel.filename, "url": f"/files/{library.wheel.filename}"}
        listed["hashes"] = {"sha256": listed_sha256 or library.wheel.sha256}
        page = json.dumps({"meta": {"api-version": "1.1"}, "files": [listed]}).encode()
        self.answers[f"/simple/{project}/"] = Answer(200, JSON_TYPE, page)
        self.answers[f"/files/{library.wheel.filename}"] = Answer(200, "application/octet-stream", body or library.data)


def serve(index: Index) -> Iterator[Index]:
    """Serves `index` on a free port of 127.0.0.1 until the generator is closed."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            """Answers the path as the index says, 404 for any other."""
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


class FailingBody:
    """A body that raises `error` once it is read: a client that went away, or one a test must not read."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    def __iter__(self) -> Iterator[bytes]:
        """Raises the error."""
        raise self.error


@dataclass(frozen=True)
class Library:
    """A library's wheel: its name, version and bytes, and the lock's view of it."""

    name: str
    version: str
    data: bytes
    marker: str | None = None  # the lock's condition (PEP 508), when it has one

    @property
    def wheel(self) -> LockedWheel:
        """The wheel as the lock pins it, with an address elsewhere that nothing may ask."""
        filename = f"{self.name.replace('-', '_')}-{self.version}-py3-none-any.whl"
        return LockedWheel(filename, hashlib.sha256(self.data).hexdigest(), ELSEWHERE + filename, None)


TIDY_DATES = Library("tidy-dates", "2.1", b"the bytes of tidy-dates 2.1's wheel")


def lock_text(libraries: Sequence[Library], project: str = "shop-flows") -> str:
    """A `pylock.toml` pinning the libraries, each with one wheel for any platform, and the project itself."""
    lines = ['lock-version = "1.0"', 'created-by = "uv"', ""]
    for library in libraries:
        wheel = library.wheel
        lines += ["[[packages]]", f'name = "{library.name}"', f'version = "{library.version}"']
        lines += [f"marker = {library.marker!r}"] if library.marker else []
        lines += [""]
        lines += ["[[packages.wheels]]", f'name = "{wheel.filename}"', f'url = "{wheel.url}"']
        lines += [f'hashes = {{ sha256 = "{wheel.sha256}" }}', ""]
    lines += ["[[packages]]", f'name = "{project}"', 'directory = { path = "." }', ""]
    return "\n".join(lines)


@dataclass(frozen=True)
class PackageFile:
    """A package file written for a test: where it is, and its checksum."""

    path: Path
    checksum: str

    def chunks(self, size: int = 65_536) -> Iterator[bytes]:
        """The file's bytes, `size` at a time, as a request's body arrives."""
        data = self.path.read_bytes()
        yield from (data[at : at + size] for at in range(0, len(data), size))

    @property
    def length(self) -> int:
        """The file's size in bytes."""
        return self.path.stat().st_size


def a_package_file(
    folder: Path,
    *,
    package: str = "shop-flows",
    version: str = "1.3",
    contract: int = 1,
    libraries: Sequence[Library] = (),
    bundled: bool = False,
    flow_code: bytes = b"the flow's code",
    carrying: Sequence[Library] | None = None,
) -> PackageFile:
    """A package file of `package` `version`, its lock pinning `libraries`, carrying them when `bundled`.

    `carrying` puts other libraries' bytes in the file in their place, for a file that lies.
    """
    folder.mkdir(parents=True, exist_ok=True)
    wheel = folder / f"{package.replace('-', '_')}-{version}-py3-none-any.whl"
    wheel.write_bytes(flow_code)
    carried: list[Path] = []
    for library in (libraries if carrying is None else carrying) if bundled else ():
        carried.append(folder / library.wheel.filename)
        carried[-1].write_bytes(library.data)
    manifest = Manifest(package, version, "The shop's flows.", contract, wheel.name, bundled, {"entries": []})
    path = folder / f"{package}-{version}.fcon"
    checksum = write_package_file(path, manifest, lock_text(libraries, package), wheel, carried)
    return PackageFile(path, checksum)


def _a_small_zip() -> bytearray:
    """A zip of one member, "ab", with no comment."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("ab", b"x")
    return bytearray(buffer.getvalue())


def a_zip_declaring_a_large_directory() -> bytes:
    """A small zip whose end record declares a central directory of 4 GB, which `zipfile` would read whole."""
    data = _a_small_zip()
    data[-10:-6] = struct.pack("<L", 0xFFFFFFFE)  # the end record's directory size
    return bytes(data)


def a_zip_naming_a_member_in_broken_utf_8() -> bytes:
    """A zip whose one member's name is flagged UTF-8 and isn't: `zipfile` raises `UnicodeDecodeError` opening it."""
    data = _a_small_zip()
    at = data.index(b"PK\x01\x02")  # the member's central directory entry
    data[at + 8 : at + 10] = struct.pack("<H", 0x800)  # its flags: the name is UTF-8
    data[at + 46 : at + 48] = b"\xff\xfe"  # its name
    return bytes(data)
