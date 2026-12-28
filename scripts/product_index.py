"""Serve the checkout's libraries as a local package index, for the SAP template (#125, design 4).

    uv run scripts/product_index.py                 # build, then serve on http://127.0.0.1:8140/
    uv run scripts/product_index.py --port 8150 --folder some/where

A copy of the template depends on the SAP connector, which no release publishes (#243 moves both to
a private repository). Everything else is on the published index (scripts/release.py). This builds a wheel of fcon-sdk, fcon-cli, fcon-server and every package under
packages/connectors/ from this checkout, into dist/product-index/ (their old wheels cleared first), and
serves that folder on 127.0.0.1 only. The folder's listing is a flat index: a template's
pyproject.toml names it with `format = "flat"` and `explicit = true`. It goes when #243 moves
the template. scripts/release.py builds a release's wheels with `build_wheels`.
"""

import argparse
import subprocess
import sys
import tomllib
from collections.abc import Callable, Sequence
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PORT = 8140  # the address a template's pyproject.toml names
PRODUCT = ["fcon-sdk", "fcon-cli", "fcon-server"]

type Runner = Callable[..., object]
type Wait = Callable[[ThreadingHTTPServer], None]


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
    return _IndexServer(("127.0.0.1", port), partial(SimpleHTTPRequestHandler, directory=folder))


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
    try:
        build_wheels(root, product_packages(root), folder, run)
    except subprocess.CalledProcessError as err:
        print(f"product_index.py: could not build {err.cmd[3]}; its output is above.", file=sys.stderr)
        return 2
    try:
        server = make_server(folder, args.port)
    except OSError as err:
        print(f"product_index.py: cannot serve on 127.0.0.1:{args.port} ({err.strerror}).", file=sys.stderr)
        print("Stop what uses the port, or choose another with --port.", file=sys.stderr)
        return 2
    with server:
        print(f"Serving {folder} at http://127.0.0.1:{server.server_address[1]}/ - stop it with Ctrl+C.", flush=True)
        try:
            wait(server)
        except KeyboardInterrupt:
            print("Stopped.")
    return 0


if __name__ == "__main__":  # pragma: no cover - the command a person runs; main() is tested
    sys.exit(main(sys.argv[1:]))
