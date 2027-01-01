"""The self-check of a connector package that signs in with OAuth2, in the package host (oauth2-tokens design decision 10; issue 88, A14).

The supervisor signs each set side in before the host starts and hands it, as for a task, the
side's base address, its access token as the secret `access_token` and the side's `sign_in`; a
side whose sign-in failed is handed only why (`sign_in_failed`). The side's line is its sign-in:
its check, a stream and an operation make signed-in calls with the side's own token; a failed
sign-in is the side's failed line, and its streams or operations are not tried. Each test
installs a POS connector package and a flow package binding it, and serves frames in this process.
"""

import io
import textwrap
import threading
import uuid
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

import pytest

from fcon_sdk.boundary.frames import Frame, read_frame, write_frame
from fcon_sdk.boundary.host import serve
from fcon_sdk.boundary.self_check import CheckLine

READ_TOKEN, WRITE_TOKEN = "r34d-acc3ss-t0k3n", "wr1te-acc3ss-t0k3n"
REFUSED = "sign-in failed: the client is not accepted. Fix the connection's secrets"

POS = """
import fcon_sdk as fc
from fcon_sdk.kit import Capabilities, ConnectorPackage, OAuth2, Operation, Stream


class PosConnection(fc.Settings):
    token_url: str = "https://pos.example.test/oauth/token"
    base_url: str = "https://pos.example.test/api"
    client_id: str
    client_secret: fc.Secret = fc.Secret("client-secret")
    refresh_token: fc.Secret = fc.Secret("refresh-token")


def check(ctx):
    ctx.http.signed_in("GET", ctx.settings.base_url + "/organizations")


class Invoices(fc.Source):
    def read(self, ctx, pos, partition=None):
        ctx.http.signed_in("GET", ctx.settings.base_url + "/invoices")
        yield fc.Block([{"invoice_id": "1"}], last=True)


class Prices(fc.Destination):
    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def write_each(self, ctx, change):
        raise AssertionError("the self-check never writes")


def check_price(ctx):
    ctx.http.signed_in("GET", ctx.settings.base_url + "/items")


package = ConnectorPackage(
    "fcon-connector-pos",
    system="POS",
    connection=PosConnection,
    check=%(check)s,
    capabilities=Capabilities(read_modes=("full",), repeat_safe="update_by_key"),
    streams=[Stream("invoices", Invoices, key="invoice_id", change=fc.Full())],
    operations=[Operation("prices", Prices, key="sku", check_write=check_price)],
    sign_in=OAuth2(
        grant="refresh_token",
        token_url="token_url",
        client_id="client_id",
        client_secret="client_secret",
        refresh_token="refresh_token",
        base_url="base_url",
        auth_scheme="Shop-oauthtoken",
    ),
)
"""

FLOWS = """
import fcon_sdk as fc
from %(pos)s import package as pos

invoices = fc.Dataset("invoices", source=pos.stream("invoices", connection="shop-pos"))
flow = fc.Flow("invoices-to-pos", invoices, to=[pos.operation("prices", connection="shop-pos")])
"""


class _Api(ThreadingHTTPServer):
    """The POS's web API: it keeps each call's path and Authorization header."""

    calls: list[tuple[str, str | None]]


class _Answers(BaseHTTPRequestHandler):
    """Answers every call 200."""

    def do_GET(self) -> None:  # noqa: V105  # http.server calls it
        cast(_Api, self.server).calls.append((self.path, self.headers.get("Authorization")))
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:  # the base class's name
        """Keeps the test's output quiet."""


@pytest.fixture
def api() -> Iterator[_Api]:
    server = _Api(("127.0.0.1", 0), _Answers)
    server.calls = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


type Install = Callable[..., None]


@pytest.fixture
def install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Install:
    """Installs the POS package, with or without its sign-in check, and a flow package binding it."""
    monkeypatch.syspath_prepend(str(tmp_path))  # pyright: ignore[reportUnknownMemberType]  # pytest leaves its type open

    def installed(check: str = "check") -> None:
        pos, flows = f"pos_{uuid.uuid4().hex}", f"shop_flows_{uuid.uuid4().hex}"
        (tmp_path / f"{pos}.py").write_text(textwrap.dedent(POS % {"check": check}), encoding="utf-8")
        (tmp_path / f"{flows}.py").write_text(FLOWS % {"pos": pos}, encoding="utf-8")
        info = tmp_path / "fcon_connector_pos-1.0.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(
            "Metadata-Version: 2.1\nName: fcon-connector-pos\nVersion: 1.0\n", encoding="utf-8"
        )
        (info / "entry_points.txt").write_text(f"[fcon.connectors]\npos = {pos}:package\n", encoding="utf-8")

    return installed


def address(api: _Api) -> str:
    return f"http://127.0.0.1:{api.server_address[1]}"


def signed_in(api: _Api, token: str) -> dict[str, object]:
    """A side as the supervisor hands it once signed in: its base address, its access token, its sign-in."""
    return {
        "settings": {"environment": {"base_url": address(api)}},
        "secrets": {"access_token": token},
        "sign_in": {"scheme": "Shop-oauthtoken", "origin": address(api), "allow_http": True},
    }


def check_task(read: dict[str, object], write: dict[str, object]) -> dict[str, object]:
    return {
        "type": "check",
        "package": "shop-flows",
        "contract": 1,
        "connector_package": "fcon-connector-pos",
        "connection": "shop-pos",
        "sides": {"read": read, "write": write},
    }


def lines(*frames: dict[str, object]) -> list[CheckLine]:
    incoming = io.BytesIO()
    for frame in frames:
        write_frame(incoming, frame, b"")
    incoming.seek(0)
    outgoing = io.BytesIO()
    serve(incoming, outgoing)
    outgoing.seek(0)
    sent: list[Frame] = list(iter(lambda: read_frame(outgoing), None))
    (end,) = [frame for frame in sent if frame.type == "end"]
    said = cast(list[dict[str, Any]], end.header["lines"])
    return [CheckLine(**each) for each in said]


def test_each_side_signed_in_checks_with_its_own_access_token(install: Install, api: _Api):
    install()

    said = lines(check_task(signed_in(api, READ_TOKEN), signed_in(api, WRITE_TOKEN)))

    assert said == [
        CheckLine("side", "read", "ok"),
        CheckLine("side", "write", "ok"),
        CheckLine("stream", "invoices", "ok"),
        CheckLine("operation", "prices", "ok"),
    ]
    assert sorted(api.calls) == [
        ("/invoices", f"Shop-oauthtoken {READ_TOKEN}"),
        ("/items", f"Shop-oauthtoken {WRITE_TOKEN}"),
        ("/organizations", f"Shop-oauthtoken {READ_TOKEN}"),
        ("/organizations", f"Shop-oauthtoken {WRITE_TOKEN}"),
    ]


def test_a_side_whose_sign_in_failed_is_its_failed_line_with_the_reason(install: Install, api: _Api):
    install()

    said = lines(check_task({"sign_in_failed": REFUSED}, signed_in(api, WRITE_TOKEN)))

    assert said[0] == CheckLine("side", "read", "failed", REFUSED)


def test_a_stream_whose_side_failed_its_sign_in_is_not_tried(install: Install, api: _Api):
    install()

    said = lines(check_task({"sign_in_failed": REFUSED}, signed_in(api, WRITE_TOKEN)))

    assert said[2] == CheckLine("stream", "invoices", "not_tried", "the read side could not sign in")
    assert "/invoices" not in [path for path, _ in api.calls]


def test_a_side_signed_in_without_a_sign_in_check_is_ok(install: Install, api: _Api):
    install(check="None")

    said = lines(check_task(signed_in(api, READ_TOKEN), signed_in(api, WRITE_TOKEN)))

    assert said[:2] == [CheckLine("side", "read", "ok"), CheckLine("side", "write", "ok")]
