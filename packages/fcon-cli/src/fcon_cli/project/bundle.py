"""`fcon build --bundle`: downloading each library's wheels from the lock's addresses, checked against its hashes (#65; design decision 2).

Runs on the developer's machine, for a server that reaches no package index (R2.14). The
address of each wheel is the lock's (`uv export` writes the index's file address); only HTTPS,
or plain http to this machine, is asked; a redirect may stay on the same host only; a download
is cut off past the size the lock gives, and its SHA-256 must be the lock's. `fcon build` calls
`download_libraries` with `fetch_wheel`, or a stand-in its tests pass.
"""

import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from http.client import HTTPMessage
from pathlib import Path
from typing import IO
from urllib.parse import urlsplit

from fcon_sdk.package_file import LockedLibrary, sha256_of

type Download = Callable[[str, Path, int | None], None]  # address, where to write it, the most bytes or None

WAIT_S = 60.0  # seconds: the longest wait for each connection and read of a download
THIS_MACHINE = ("127.0.0.1", "::1", "localhost")  # plain http is allowed to these only
_CHUNK = 1 << 20  # bytes written at a time


class DownloadError(Exception):
    """A wheel that could not be downloaded; its text finishes "could not be downloaded from <host>: ..."."""


class BundleError(Exception):
    """A library that can't go in the file: which (`library`), what is wrong (`problem`) and what to do (`fix`)."""

    def __init__(self, library: str, problem: str, fix: str) -> None:
        super().__init__(problem)
        self.library = library
        self.problem = problem
        self.fix = fix


class _SameHost(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only on the host first asked, by the scheme first used."""

    def __init__(self, host: str | None, scheme: str) -> None:
        self.host = host
        self.scheme = scheme

    def redirect_request(  # noqa: PLR0913  # the standard library's signature
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        """The redirected request, or `DownloadError` when it leads to another host or scheme."""
        target = urlsplit(newurl)
        if target.hostname != self.host or target.scheme != self.scheme:
            fp.close()
            raise DownloadError(f"it redirected to another host, {target.hostname}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener(url: str) -> urllib.request.OpenerDirector:
    """The opener for `url`; raises `DownloadError` for an address neither HTTPS nor on this machine.

    A download from this machine goes through no proxy, as `fcon_cli.api_client`'s calls don't.
    """
    parts = urlsplit(url)
    on_this_machine = parts.scheme == "http" and parts.hostname in THIS_MACHINE
    if parts.scheme != "https" and not on_this_machine:
        raise DownloadError("its address is neither HTTPS nor on this machine")
    handlers: list[urllib.request.BaseHandler] = [_SameHost(parts.hostname, parts.scheme)]
    if on_this_machine:
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def _copy(answer: IO[bytes], destination: Path, most_bytes: int | None) -> None:
    """Writes the answer's body to `destination`; raises `DownloadError` past `most_bytes`."""
    written = 0
    with destination.open("wb") as file:
        while chunk := answer.read(_CHUNK):
            written += len(chunk)
            if most_bytes is not None and written > most_bytes:
                raise DownloadError(f"it sent more than the lock's {most_bytes} bytes")
            file.write(chunk)


def fetch_wheel(url: str, destination: Path, most_bytes: int | None) -> None:
    """Downloads the wheel at `url` into `destination`, at most `most_bytes` when the lock gives its size.

    Raises `DownloadError`, saying why in words a finding can end with.
    """
    opener = _opener(url)
    try:
        with opener.open(url, timeout=WAIT_S) as answer:
            _copy(answer, destination, most_bytes)
    except urllib.error.HTTPError as err:
        err.close()
        raise DownloadError(f"it answered {err.code}") from None
    except urllib.error.URLError, OSError:
        raise DownloadError("it could not be reached") from None


def _download(library: LockedLibrary, folder: Path, download: Download) -> list[Path]:
    """Downloads each of `library`'s wheels into `folder`, checks each one's hash, and gives their paths."""
    paths: list[Path] = []
    for wheel in library.wheels:
        if wheel.url is None:
            raise BundleError(
                library.name,
                f"the lock gives no address for the wheel {wheel.filename}, so it can't be bundled",
                "Lock the library from a package index that gives its files' addresses, or build without --bundle.",
            )
        host = urlsplit(wheel.url).hostname
        said = f"the wheel {wheel.filename} of the library {library.name}"
        path = folder / wheel.filename
        try:
            download(wheel.url, path, wheel.size)
        except DownloadError as err:
            raise BundleError(
                library.name,
                f"{said} could not be downloaded from {host}: {err}",
                "Check that the package index can be reached from this machine, then build again.",
            ) from None
        if sha256_of(path) != wheel.sha256:
            raise BundleError(
                library.name,
                f"{said} downloaded from {host} does not match the lock's hash",
                "Check which package index the lock names and that it serves the files it locked, then build again.",
            )
        paths.append(path)
    return paths


def download_libraries(libraries: Iterable[LockedLibrary], folder: Path, download: Download) -> list[Path]:
    """Downloads every Linux wheel of every library into `folder` and gives their paths, in the lock's order.

    Raises `BundleError` for a wheel with no address, one that could not be downloaded, and one
    whose SHA-256 is not the lock's.
    """
    return [path for library in libraries for path in _download(library, folder, download)]
