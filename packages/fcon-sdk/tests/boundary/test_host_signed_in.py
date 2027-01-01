"""A connector package that signs in with OAuth2, in the package host (oauth2-tokens design decisions 6 and 7).

The host is handed the side's access token as the secret `access_token` and the task's
`sign_in` (the scheme and the base address's origin), never the sign-in's other fields: the
package's settings resolve without them, and its signed-in calls carry the token to the side's
web API. A token the system turns down ends the task `token_rejected`, a fetch batch's too.
Each test installs a POS connector package and a flow package binding it, as
test_host_connector_packages.py does, and serves frames in this process.
"""

import io
import textwrap
import threading
import uuid
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast

import pytest

from fcon_sdk.boundary.delivering import encode_changes
from fcon_sdk.boundary.frames import Frame, read_frame, write_frame
from fcon_sdk.boundary.host import serve
from fcon_sdk.changes import Change
from fcon_sdk.values import JsonValue

TOKEN = "acc3ss-t0k3n"
ACK: dict[str, object] = {"type": "ack", "cancel": False}
EVERYTHING: dict[str, object] = {"values": {}, "starts_at": None, "ends_at": None}  # a block's partition, unsliced

POS = """
import fcon_sdk as fc
from fcon_sdk.kit import Capabilities, ConnectorPackage, OAuth2, Operation, Stream


class PosConnection(fc.Settings):
    token_url: str = "https://pos.example.test/oauth/token"
    base_url: str = "https://pos.example.test/api"
    client_id: str
    client_secret: fc.Secret = fc.Secret("client-secret")
    refresh_token: fc.Secret = fc.Secret("refresh-token")


class Invoices(fc.Source):
    def read(self, ctx, pos, partition=None):
        answer = ctx.http.signed_in("GET", ctx.settings.base_url + "/invoices")
        yield fc.Block([{"invoice_id": "1", "status": answer.status}], last=True)

    def fetch(self, ctx, keys):
        answer = ctx.http.signed_in("GET", ctx.settings.base_url + "/invoices")
        yield fc.Block([{"invoice_id": key, "status": answer.status} for key in keys], last=True)


class Prices(fc.Destination):
    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def write_each(self, ctx, change):
        ctx.http.signed_in("PUT", ctx.settings.base_url + "/items/" + change.key, body=b"{}")
        return fc.Outcome("applied")


package = ConnectorPackage(
    "fcon-connector-pos",
    system="POS",
    connection=PosConnection,
    capabilities=Capabilities(read_modes=("full",), repeat_safe="update_by_key"),
    streams=[Stream("invoices", Invoices, key="invoice_id", change=%(change)s)],
    operations=[Operation("prices", Prices, key="sku")],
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
    """The POS's web API: it keeps each request's Authorization header, and answers 401 when told to."""

    authorizations: list[str | None]
    rejects: bool = False


class _Answers(BaseHTTPRequestHandler):
    """Answers every call 200, or 401 while the API rejects tokens."""

    def _answer(self) -> None:
        server = cast(_Api, self.server)
        server.authorizations.append(self.headers.get("Authorization"))
        # Read before answering: on macOS an unread body resets the connection, a passing error, not a 401.
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(401 if server.rejects else 200)
        self.end_headers()

    def do_GET(self) -> None:  # noqa: V105  # http.server calls it
        self._answer()

    def do_PUT(self) -> None:  # noqa: V105  # http.server calls it
        self._answer()

    def log_message(self, format: str, *args: object) -> None:  # the base class's name
        """Keeps the test's output quiet."""


@pytest.fixture(scope="module")
def api_server() -> Iterator[_Api]:
    """The POS's web API, for the module's tests."""
    server = _Api(("127.0.0.1", 0), _Answers)
    server.authorizations = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def api(api_server: _Api) -> _Api:
    """The POS's web API, accepting tokens, asked nothing yet."""
    api_server.authorizations.clear()
    api_server.rejects = False
    return api_server


def address(api: _Api) -> str:
    return f"http://127.0.0.1:{api.server_address[1]}"


type Install = Callable[..., str]


@pytest.fixture
def install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Install:
    """Installs the POS package, its change as given, and a flow package binding it; gives the flow package's module."""
    monkeypatch.syspath_prepend(str(tmp_path))  # pyright: ignore[reportUnknownMemberType]  # pytest leaves its type open

    def installed(change: str = "fc.Full()") -> str:
        pos, flows = f"pos_{uuid.uuid4().hex}", f"shop_flows_{uuid.uuid4().hex}"
        (tmp_path / f"{pos}.py").write_text(textwrap.dedent(POS % {"change": change}), encoding="utf-8")
        (tmp_path / f"{flows}.py").write_text(FLOWS % {"pos": pos}, encoding="utf-8")
        info = tmp_path / "fcon_connector_pos-1.0.dist-info"
        info.mkdir(exist_ok=True)
        (info / "METADATA").write_text(
            "Metadata-Version: 2.1\nName: fcon-connector-pos\nVersion: 1.0\n", encoding="utf-8"
        )
        (info / "entry_points.txt").write_text(f"[fcon.connectors]\npos = {pos}:package\n", encoding="utf-8")
        return flows

    return installed


def host(*frames: dict[str, object] | tuple[dict[str, object], bytes]) -> list[Frame]:
    """Runs the host on these frames from the supervisor, and gives every frame it sent."""
    incoming = io.BytesIO()
    for frame in frames:
        header, body = frame if isinstance(frame, tuple) else (frame, b"")
        write_frame(incoming, header, body)
    incoming.seek(0)
    outgoing = io.BytesIO()
    serve(incoming, outgoing)
    outgoing.seek(0)
    return list(iter(lambda: read_frame(outgoing), None))


def ending(frames: list[Frame]) -> dict[str, JsonValue]:
    (end,) = [frame for frame in frames if frame.type in ("end", "outcomes")]
    return end.header


def handed(api: _Api) -> dict[str, object]:
    """What the worker hands a task of the side: its base address, its access token, its sign-in; no other sign-in field."""
    return {
        "settings": {"environment": {"base_url": address(api)}},
        "secrets": {"access_token": TOKEN},
        "sign_in": {"scheme": "Shop-oauthtoken", "origin": address(api), "allow_http": True},
    }


def read_task(flows: str, api: _Api, **changes: object) -> dict[str, object]:
    task: dict[str, object] = {"type": "read", "package": "shop-flows", "contract": 1, "modules": [flows]}
    return task | {"dataset": "invoices"} | handed(api) | changes


def deliver_task(flows: str, api: _Api) -> tuple[dict[str, object], bytes]:
    task: dict[str, object] = {
        "type": "deliver",
        "package": "shop-flows",
        "contract": 1,
        "modules": [flows],
        "route": "prices",
        "delivery_id": "d-1",
        "block_no": 0,
        "partition": EVERYTHING,
        "kind": "changes",
        "block_key": "d-1:0",
        "reverse": False,
    }
    task |= handed(api)
    change = Change("SKU-1#0", "upsert", "SKU-1", {"sku": "SKU-1", "price": "1.00"}, "d-1:0:SKU-1")
    return task, encode_changes([change])


def test_a_read_signs_in_with_the_access_token_it_is_handed(install: Install, api: _Api):
    flows = install()

    end = ending(host(read_task(flows, api), ACK))

    assert (end["outcome"], api.authorizations) == ("done", [f"Shop-oauthtoken {TOKEN}"])


def test_a_read_whose_token_is_turned_down_ends_token_rejected(install: Install, api: _Api):
    flows = install()
    api.rejects = True

    assert ending(host(read_task(flows, api)))["outcome"] == "token_rejected"


def test_a_delivery_signs_in_with_the_access_token_it_is_handed(install: Install, api: _Api):
    flows = install()

    host(deliver_task(flows, api))

    assert api.authorizations == [f"Shop-oauthtoken {TOKEN}"]


def test_a_delivery_whose_token_is_turned_down_ends_token_rejected(install: Install, api: _Api):
    flows = install()
    api.rejects = True

    assert ending(host(deliver_task(flows, api)))["outcome"] == "token_rejected"


def test_a_fetch_whose_token_is_turned_down_ends_the_whole_task_token_rejected(install: Install, api: _Api):
    flows = install("fc.Events()")
    api.rejects = True

    frames = host(read_task(flows, api, fetch=["1", "2"], fetch_batch_size=1))

    assert ([frame.type for frame in frames if frame.type != "log"], ending(frames)["outcome"]) == (
        ["end"],
        "token_rejected",
    )


def test_a_task_handed_no_sign_in_refuses_a_signed_in_call(install: Install, api: _Api):
    flows = install()

    end = ending(host(read_task(flows, api, sign_in=None)))

    assert (end["outcome"], str(end["reason"]).split(":")[0], api.authorizations) == ("lasting", "not-signed-in", [])
