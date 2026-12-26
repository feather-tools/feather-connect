"""A connector package whose operator chose how each side signs in, in the package host (http-connector design decision 2).

The host is handed the side's key or password as the secret `sign_in_secret` and the task's
`sign_in`, never the choice's fields but the base address. A refused key ends the whole task for
good, a fetch's too, so no key of a batch is set aside for it; what the package logs is masked,
the password's Basic form as well. In a self-check only the package's own check can try a key.
Each test installs a shop package and a flow package binding it, and serves frames in this process.
"""

import io
import threading
import uuid
from base64 import b64encode
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast

import pytest

from fcon_sdk.boundary.frames import Frame, read_frame, write_frame
from fcon_sdk.boundary.host import serve

KEY, PASSWORD = "k3y-0f-the-shop", "p4ssw0rd-0f-the-shop"
BASIC = b64encode(f"shop:{PASSWORD}".encode()).decode()

SHOP = """
from typing import Literal

import fcon_sdk as fc
from fcon_sdk.kit import ApiKey, Capabilities, ConnectorPackage, NoSignIn, SignInChoice, Stream, UserPassword


class ShopConnection(fc.Settings):
    sign_in: Literal["none", "api_key", "password"]
    base_url: str
    header: str = "X-Api-Key"
    api_key: fc.Secret = fc.Secret("api-key")
    user: str | None = None
    password: fc.Secret = fc.Secret("password")


def check(ctx):
    ctx.http.signed_in("GET", ctx.settings.base_url + "/me")


class Orders(fc.Source):
    def read(self, ctx, pos, partition=None):
        answer = ctx.http.signed_in("GET", ctx.settings.base_url + "/orders")
        ctx.log.info("answered %%s with %%s", answer.body.decode(), sorted(vars(ctx.settings)))
        yield fc.Block([{"order_id": "1", "said": answer.body.decode()}], last=True)

    def fetch(self, ctx, keys):
        ctx.http.signed_in("GET", ctx.settings.base_url + "/orders")
        yield fc.Block([{"order_id": key} for key in keys], last=True)


package = ConnectorPackage(
    "fcon-connector-shop",
    system="Shop",
    connection=ShopConnection,
    check=%(check)s,
    capabilities=Capabilities(read_modes=("full",)),
    streams=[Stream("orders", Orders, key="order_id", change=%(change)s)],
    sign_in=SignInChoice(kinds={"none": NoSignIn(), "api_key": ApiKey(), "password": UserPassword()}),
)
"""

FLOWS = """
import fcon_sdk as fc
from %(shop)s import package as shop

orders = fc.Dataset("orders", source=shop.stream("orders", connection="shop-api"))
"""


class _Api(ThreadingHTTPServer):
    """The shop's web API: it counts its calls, and answers 401 when told to."""

    calls: int
    rejects: bool


class _Answers(BaseHTTPRequestHandler):
    """Answers every call with the sign-in it was sent, repeated."""

    def do_GET(self) -> None:  # noqa: V105  # http.server calls it
        server = cast(_Api, self.server)
        server.calls += 1
        said = f"{self.headers.get('X-Api-Key')} {self.headers.get('Authorization')}".encode()
        self.send_response(401 if server.rejects else 200)
        self.send_header("Content-Length", str(len(said)))
        self.end_headers()
        self.wfile.write(said)

    def log_message(self, format: str, *args: object) -> None:  # the base class's name
        """Keeps the test's output quiet."""


@pytest.fixture
def api() -> Iterator[_Api]:
    server = _Api(("127.0.0.1", 0), _Answers)
    server.calls, server.rejects = 0, False
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


type Install = Callable[..., str]


@pytest.fixture
def install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Install:
    """Installs the shop package and a flow package binding it; gives the flow package's module."""
    monkeypatch.syspath_prepend(str(tmp_path))  # pyright: ignore[reportUnknownMemberType]  # pytest leaves its type open

    def installed(change: str = "fc.Full()", check: str = "check") -> str:
        shop, flows = f"shop_{uuid.uuid4().hex}", f"shop_flows_{uuid.uuid4().hex}"
        (tmp_path / f"{shop}.py").write_text(SHOP % {"change": change, "check": check}, encoding="utf-8")
        (tmp_path / f"{flows}.py").write_text(FLOWS % {"shop": shop}, encoding="utf-8")
        info = tmp_path / "fcon_connector_shop-1.0.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(
            "Metadata-Version: 2.1\nName: fcon-connector-shop\nVersion: 1.0\n", encoding="utf-8"
        )
        (info / "entry_points.txt").write_text(f"[fcon.connectors]\nshop = {shop}:package\n", encoding="utf-8")
        return flows

    return installed


def side(api: _Api, **sign_in: str) -> dict[str, object]:
    """A side as the supervisor hands it: its base address, its one secret, how it signs in."""
    address = f"http://127.0.0.1:{api.server_address[1]}"
    whose = {"side": "read", "connection": "shop-api", "origin": address, "allow_http": True}
    return {
        "settings": {"environment": {"base_url": address}},
        "secrets": {"sign_in_secret": PASSWORD if sign_in["kind"] == "password" else KEY},
        "sign_in": sign_in | whose,
    }


def by_key(api: _Api) -> dict[str, object]:
    return side(api, kind="api_key", header="X-Api-Key")


def by_password(api: _Api) -> dict[str, object]:
    return side(api, kind="password", user="shop")


def read_task(flows: str, handed: dict[str, object], **changes: object) -> dict[str, object]:
    task: dict[str, object] = {"type": "read", "package": "shop-flows", "contract": 1, "modules": [flows]}
    return task | {"dataset": "orders"} | handed | changes


def check_task(read: dict[str, object]) -> dict[str, object]:
    return {
        "type": "check",
        "package": "shop-flows",
        "contract": 1,
        "connector_package": "fcon-connector-shop",
        "connection": "shop-api",
        "sides": {"read": read, "write": {}},
    }


def host(*frames: dict[str, object]) -> tuple[list[Frame], bytes]:
    """Runs the host on these frames from the supervisor; gives every frame it sent, and all it sent as it left."""
    incoming, outgoing = io.BytesIO(), io.BytesIO()
    for frame in frames:
        write_frame(incoming, frame, b"")
    incoming.seek(0)
    serve(incoming, outgoing)
    sent = outgoing.getvalue()
    outgoing.seek(0)
    return list(iter(lambda: read_frame(outgoing), None)), sent


def end_of(frames: list[Frame]) -> tuple[object, object]:
    (end,) = [frame for frame in frames if frame.type == "end"]
    return end.header["outcome"], end.header.get("reason")


ACK: dict[str, object] = {"type": "ack", "cancel": False}
REFUSED = "shop-api's system refused the API key of the read side: check the connection's sign-in"


def test_a_read_needs_no_value_of_the_choice_but_the_base_address(install: Install, api: _Api):
    frames, _ = host(read_task(install(), by_key(api)), ACK)

    (log,) = [frame.header["message"] for frame in frames if frame.type == "log"]
    assert str(log).endswith("with ['base_url', 'header', 'user']")  # the last two as the code's defaults have them


def test_a_key_the_system_repeats_never_leaves_the_host(install: Install, api: _Api):
    frames, sent = host(read_task(install(), by_key(api)), ACK)

    assert (end_of(frames), KEY.encode() in sent) == (("done", None), False)


def test_a_password_the_system_repeats_as_it_was_sent_never_leaves_the_host(install: Install, api: _Api):
    frames, sent = host(read_task(install(), by_password(api)), ACK)

    (log,) = [str(frame.header["message"]) for frame in frames if frame.type == "log"]
    assert ("Basic ****" in log, BASIC.encode() in sent) == (True, False)


def test_a_read_whose_key_is_refused_fails_saying_what_to_check(install: Install, api: _Api):
    api.rejects = True

    assert end_of(host(read_task(install(), by_key(api)))[0]) == ("lasting", REFUSED)


def test_a_fetch_whose_key_is_refused_fails_the_whole_task(install: Install, api: _Api):
    api.rejects = True

    frames, _ = host(read_task(install("fc.Events()"), by_key(api), fetch=["1", "2"], fetch_batch_size=1))

    assert ([frame.type for frame in frames], end_of(frames), api.calls) == (["end"], ("lasting", REFUSED), 1)


def lines(frames: list[Frame]) -> list[tuple[object, object, object]]:
    (end,) = [frame for frame in frames if frame.type == "end"]
    said = cast(list[dict[str, object]], end.header["lines"])
    return [(line["name"], line["outcome"], line["reason"]) for line in said]


def test_a_self_check_says_which_sign_in_was_refused(install: Install, api: _Api):
    install()
    api.rejects = True

    assert lines(host(check_task(by_key(api)))[0])[0] == ("read", "failed", REFUSED)


def test_a_self_check_masks_a_password_as_it_was_sent(install: Install, api: _Api):
    install()

    _, sent = host(check_task(by_password(api)))

    assert (api.calls, BASIC.encode() in sent) == (2, False)


def test_a_key_no_check_tried_is_not_said_to_be_ok(install: Install, api: _Api):
    install(check="None")

    said = lines(host(check_task(by_key(api)))[0])

    assert (said[0], said[2]) == (("read", "not_tried", "the package has no sign-in check"), ("orders", "ok", None))
