"""Serve the checkout's packages as a local package index, to try a project on unreleased changes.

    uv run scripts/product_index.py                 # build, then serve on http://127.0.0.1:8140/simple/
    uv run scripts/product_index.py --port 8150 --folder some/where

A released version is on the published index (scripts/release.py); this serves what the checkout
holds now. It builds a wheel of fcon-sdk, fcon-cli, fcon-server and every package under
packages/connectors/ from this checkout, into dist/product-index/ (their old wheels cleared
first), writes the pages a release publishes beside them, in site/, and serves those on 127.0.0.1
only. The pages give each wheel's checksum, which `fcon dev` and `fcon build` need. A project takes
this index in place of the published one while UV_INDEX names it, its own files unchanged
(docs/project-commands.md, "Before the first release").
scripts/release.py builds a release's wheels with `build_wheels` and its pages with `write_index`.
"""

import argparse
import hashlib
import html
import os
import subprocess
import sys
import tomllib
from collections.abc import Callable, Iterable, Sequence
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PORT = 8140
INDEX_NAME = "feather-connect"  # what a project's pyproject.toml calls the published index
PRODUCT = ["fcon-sdk", "fcon-cli", "fcon-server"]

type Runner = Callable[..., object]
type Wait = Callable[[ThreadingHTTPServer], None]


class NoWheelsError(Exception):
    """An index asked for of a folder that holds no wheel."""


def product_packages(root: Path) -> list[str]:
    """The packages the index serves: the product's three, then each connector package found, by name."""
    files = (root / "packages" / "connectors").glob("*/pyproject.toml")
    connectors = sorted(tomllib.loads(file.read_text(encoding="utf-8"))["project"]["name"] for file in files)
    return [*PRODUCT, *connectors]


def build_wheels(root: Path, names: Sequence[str], folder: Path, run: Runner) -> None:
    """Clears the folder's old wheels of these packages, then builds a wheel of each into it with `uv build`.

    The folder may be a developer's own (`--folder`): every other file in it is kept. A wheel's
    file name starts with its package's name in lower case with `_` for `-`, then `-`.
    Raises subprocess.CalledProcessError when a build fails.
    """
    folder.mkdir(parents=True, exist_ok=True)
    built = {name.lower().replace("-", "_") for name in names}
    for old in folder.glob("*.whl"):
        if old.name.split("-", 1)[0].lower() in built:
            old.unlink()
    for name in names:
        run(["uv", "build", "--package", name, "--wheel", "-o", str(folder)], cwd=root, check=True)


def sha256_of(path: Path) -> str:
    """The file's SHA-256, in hex."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def project_of(wheel: Path) -> str:
    """The package a wheel is of, as an index's address takes it: fcon_sdk-0.1.0-... is of fcon-sdk."""
    return wheel.name.split("-", 1)[0].replace("_", "-").lower()


def _page(title: str, links: Iterable[tuple[str, str]]) -> str:
    """A page of a simple package index (PEP 503): a link for each (address, text)."""
    anchors = "".join(f'<a href="{html.escape(address)}">{html.escape(text)}</a><br>\n' for address, text in links)
    return (
        '<!DOCTYPE html>\n<html lang="en">\n<head><meta charset="utf-8">'
        f'<meta name="pypi:repository-version" content="1.0"><title>{html.escape(title)}</title></head>\n'
        f"<body>\n<h1>{html.escape(title)}</h1>\n{anchors}</body>\n</html>\n"
    )


def write_index(wheels: Path, site: Path) -> None:
    """Writes the package index of every wheel in `wheels` into `site`, under simple/, the wheels beside their page.

    Raises `NoWheelsError` when there is no wheel: a release replaces the published site whole, so an empty one
    would take every released version away.
    """
    by_project: dict[str, list[Path]] = {}
    for wheel in sorted(wheels.glob("*.whl")):
        by_project.setdefault(project_of(wheel), []).append(wheel)
    if not by_project:
        raise NoWheelsError(f"There is no wheel in {wheels}, so the index would be empty. Nothing was written.")
    simple = site / "simple"
    for project, files in by_project.items():
        folder = simple / project
        folder.mkdir(parents=True, exist_ok=True)
        for wheel in files:
            (folder / wheel.name).write_bytes(wheel.read_bytes())
        links = [(f"{wheel.name}#sha256={sha256_of(wheel)}", wheel.name) for wheel in files]
        (folder / "index.html").write_text(_page(project, links), encoding="utf-8")
    links = [(f"{project}/", project) for project in by_project]
    (simple / "index.html").write_text(_page("Feather Connect's packages", links), encoding="utf-8")


class _Pages(SimpleHTTPRequestHandler):
    """Answers with the index's files, each asked for again every time.

    uv keeps an index's page for some minutes unless told not to, and would go on giving the wheels of
    the build before, whose version is the same and whose checksum is not.
    """

    def end_headers(self) -> None:
        """Ends the answer's headers, after the one that says to ask again."""
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()


class _IndexServer(ThreadingHTTPServer):
    """The index's HTTP server, which refuses a port already in use on every system.

    On Windows, SO_REUSEADDR (which HTTPServer sets) lets a second server bind a port in use, so
    it is not set there; elsewhere it only allows a quick restart after a stop.
    """

    allow_reuse_address = sys.platform != "win32"


def make_server(folder: Path, port: int) -> ThreadingHTTPServer:
    """A server, bound to 127.0.0.1 only, whose pages are the folder's files and its listing.

    Raises OSError when the port cannot be had.
    """
    return _IndexServer(("127.0.0.1", port), partial(_Pages, directory=folder))


def main(
    argv: Sequence[str], root: Path = ROOT, run: Runner = subprocess.run, wait: Wait = ThreadingHTTPServer.serve_forever
) -> int:
    """Builds the wheels and serves them until Ctrl+C; 0 when stopped, 2 on a problem it reports.

    `run` runs a command and `wait` answers requests until Ctrl+C; the tests pass their own.
    """
    parser = argparse.ArgumentParser(prog="product_index.py", description="Serve the product's wheels locally.")
    parser.add_argument(
        "--port", type=int, default=DEFAULT_PORT, help=f"the port on 127.0.0.1 (default {DEFAULT_PORT})"
    )
    parser.add_argument("--folder", type=Path, help="where the wheels go (default dist/product-index/)")
    args = parser.parse_args(argv)
    # Absolute once, from where the command is run: `uv build` runs in the checkout, the rest here.
    folder: Path = (args.folder or root / "dist" / "product-index").absolute()
    site = folder / "site"
    os.environ.pop("UV_INDEX", None)  # set for a project, it names this very index, which answers nothing yet
    try:
        build_wheels(root, product_packages(root), folder, run)
        write_index(folder, site)
    except subprocess.CalledProcessError as err:
        print(f"product_index.py: could not build {err.cmd[3]}; its output is above.", file=sys.stderr)
        return 2
    try:
        server = make_server(site, args.port)
    except OSError as err:
        print(f"product_index.py: cannot serve on 127.0.0.1:{args.port} ({err.strerror}).", file=sys.stderr)
        print("Stop what uses the port, or choose another with --port.", file=sys.stderr)
        return 2
    with server:
        address = f"http://127.0.0.1:{server.server_address[1]}/simple/"
        print(f"Serving {folder} at {address} - stop it with Ctrl+C.")
        print(f"A project uses it while UV_INDEX is {INDEX_NAME}={address}", flush=True)
        try:
            wait(server)
        except KeyboardInterrupt:
            print("Stopped.")
    return 0


if __name__ == "__main__":  # pragma: no cover - the command a person runs; main() is tested
    sys.exit(main(sys.argv[1:]))
