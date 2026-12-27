"""A list read through the real package host: every block it gives fits a frame, however the transforms leave its records.

Review 5, level 2.2 and test weakness 4: the host names each record a dataset transform skips in its
block's header, by the dataset's key, which may not be the stream's (check of round 5, level 2.2);
the host splits what one header can't take.
A local web API answers the list; the supervisor's answers are written into the host's input
before it runs, as in the SDK's own host tests.
"""

import io
import json
import textwrap
import threading
import uuid
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast

import pytest

from fcon_sdk.boundary.frames import Frame, read_frame, write_frame
from fcon_sdk.boundary.host import serve

LONG_KEYS = [f"{n:03}" + "k" * 127 for n in range(500)]  # 500 keys of 130 letters: more than one header takes

PACKAGE = """
import fcon_sdk as fc
import fcon_connector_http as http

orders = fc.Dataset(
    "orders",
    source=http.package.stream("records", connection="shop-api", path="/orders", key="id"),
    key="external_id",
    change=fc.Full(),
)

@orders.transform
def skip_every_order(change, ctx):
    return fc.Skip
"""


class _Orders(BaseHTTPRequestHandler):
    """Answers the list with one page of 500 orders: a short id, the stream's key, and one of `LONG_KEYS`, the dataset's."""

    def do_GET(self) -> None:
        body = json.dumps([{"id": n, "external_id": key} for n, key in enumerate(LONG_KEYS)]).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # the base class's name
        """Keeps the test's output quiet."""


@pytest.fixture
def web_api() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Orders)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.fixture
def package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """Writes the package module under a name of its own and gives the name."""
    monkeypatch.syspath_prepend(str(tmp_path))  # pyright: ignore[reportUnknownMemberType]  # pytest leaves its type open
    name = f"shop_flows_{uuid.uuid4().hex}"
    (tmp_path / f"{name}.py").write_text(textwrap.dedent(PACKAGE), encoding="utf-8")
    return name


def host_read(module: str, web_api: str, acks: int) -> list[Frame]:
    """Runs the host on a read task of the module's dataset and `acks` answers to its blocks; gives every frame it sent."""
    incoming = io.BytesIO()
    task = {
        "type": "read",
        "package": "shop-flows",
        "contract": 1,
        "modules": [module],
        "dataset": "orders",
        "position": None,
        "settings": {"environment": {"base_url": web_api, "sign_in": "none"}},
        "secrets": {},
        "sign_in": {"kind": "none", "origin": web_api},
    }
    write_frame(incoming, task)
    for _ in range(acks):
        write_frame(incoming, {"type": "ack", "cancel": False})
    incoming.seek(0)
    outgoing = io.BytesIO()
    serve(incoming, outgoing)
    outgoing.seek(0)
    return list(iter(lambda: read_frame(outgoing), None))


def test_a_block_whose_every_record_a_transform_skips_fits_its_frames_by_the_datasets_key(package: str, web_api: str):
    frames = host_read(package, web_api, acks=5)

    blocks = [frame.header for frame in frames if frame.type == "block"]
    assert (
        frames[-1].header["outcome"],
        [key for block in blocks for key in cast(list[str], block["skipped"])],
        [block["last"] for block in blocks],
    ) == ("done", LONG_KEYS, [False, False, False, False, True])
