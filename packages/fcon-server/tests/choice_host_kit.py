"""A package whose connection offers a choice of sign-in, run in a real host, and the web API it calls (spec: sign-in-choice).

`install` puts the package, `fcon-connector-shop`, and its metadata beside the flow package:
its stream reads "/orders" and its operation puts "/prices/<sku>", both through
`ctx.http.signed_in`; the read notes every setting and secret it was given, and logs them.
`WebApi` answers 200 and keeps each call's headers, or 401 while told to refuse.
"""

import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast

_PACKAGE = """
import json
from pathlib import Path
from typing import Literal

import fcon_sdk as fc
from fcon_sdk.kit import (
    ApiKey, Capabilities, ConnectorPackage, NoSignIn, OAuth2, Operation, SignInChoice, Stream, UserPassword
)

NOTES = Path(%(notes)r)


class HttpSettings(fc.Settings):
    sign_in: Literal["none", "api_key", "password", "client_details"]
    base_url: str
    header: str = "X-Api-Key"
    api_key: fc.Secret = fc.Secret("api-key")
    user: str | None = None
    password: fc.Secret = fc.Secret("password")
    token_url: str | None = None
    client_id: str | None = None
    client_secret: fc.Secret = fc.Secret("client-secret")
    page_size: int = 100


def _noted(ctx):
    given = {}
    for each in type(ctx.settings).setting_fields:
        value = getattr(ctx.settings, each.name, None)
        if isinstance(value, fc.Secret):
            try:
                value = value.reveal()
            except fc.FlowCodeError:
                value = None
        given[each.name] = value
    NOTES.write_text(json.dumps(given), encoding="utf-8")


class Orders(fc.Source):
    def read(self, ctx, pos, partition=None):
        _noted(ctx)
        answer = ctx.http.signed_in("GET", ctx.settings.base_url + "/orders")
        yield fc.Block([{"id": "1001", "sku": "SKU-1", "status": answer.status}], last=True)


class Prices(fc.Destination):
    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def write_each(self, ctx, change):
        ctx.http.signed_in("PUT", ctx.settings.base_url + "/prices/" + change.key, body=b"{}")
        return fc.Outcome("applied")


def check(ctx):
    ctx.http.signed_in("GET", ctx.settings.base_url + "/orders")


package = ConnectorPackage(
    "fcon-connector-shop",
    system="shop",
    connection=HttpSettings,
    check=check,
    capabilities=Capabilities(read_modes=("full",), repeat_safe="update_by_key"),
    streams=[Stream("orders", Orders, key="id", change=fc.Full())],
    operations=[Operation("prices", Prices, key="sku")],
    sign_in=SignInChoice(
        kinds={
            "none": NoSignIn(),
            "api_key": ApiKey(),
            "password": UserPassword(),
            "client_details": OAuth2(
                grant="client_credentials",
                token_url="token_url",
                client_id="client_id",
                client_secret="client_secret",
                base_url="base_url",
            ),
        }
    ),
)
"""

FLOWS = """
import fcon_sdk as fc
from %(module)s import package as shop

orders = fc.Dataset("orders", source=shop.stream("orders", connection="shop-api"))
flow = fc.Flow("orders-to-shop", orders, to=[shop.operation("prices", connection="shop-api")])
"""


def install(folder: Path, module: str) -> Path:
    """Puts the package in `folder` as the module `module`, and gives the file its reads note what they were given in."""
    notes = folder / "given.json"
    (folder / f"{module}.py").write_text(_PACKAGE % {"notes": str(notes)}, encoding="utf-8")
    info = folder / "fcon_connector_shop-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: fcon-connector-shop\nVersion: 1.0\n", encoding="utf-8")
    (info / "entry_points.txt").write_text(f"[fcon.connectors]\nshop = {module}:package\n", encoding="utf-8")
    return notes


def given(notes: Path) -> dict[str, object]:
    """What the package's read was given of each setting and secret."""
    return json.loads(notes.read_text(encoding="utf-8"))


class _Server(ThreadingHTTPServer):
    """The web API's server: the calls it got, and whether it refuses them."""

    calls: list[dict[str, str]]
    refuses: bool = False


class _Answers(BaseHTTPRequestHandler):
    """Answers every call 200, or 401 while the API refuses."""

    def _answer(self) -> None:
        server = cast(_Server, self.server)
        server.calls.append({name.lower(): value for name, value in self.headers.items()})
        self.send_response(401 if server.refuses else 200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: V105  # http.server calls it
        self._answer()

    def do_PUT(self) -> None:  # noqa: V105  # http.server calls it
        self._answer()

    def log_message(self, format: str, *args: object) -> None:  # the base class's name
        """Keeps the test's output quiet."""


@dataclass
class WebApi:
    """The shop's web API, a local server of the test's own."""

    server: _Server = field(repr=False)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    @property
    def calls(self) -> list[dict[str, str]]:
        """The headers of each call it got, their names in lower case."""
        return self.server.calls

    def refuses(self) -> None:
        """Answers 401 to every call from now on."""
        self.server.refuses = True


def serving() -> Iterator[WebApi]:
    """A web API served until the test ends: the body of a fixture."""
    server = _Server(("127.0.0.1", 0), _Answers)
    server.calls = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield WebApi(server)
    server.shutdown()
    server.server_close()
