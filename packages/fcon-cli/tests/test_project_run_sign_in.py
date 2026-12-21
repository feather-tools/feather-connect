"""`fcon run` and `fcon data deliver` of a connector package that signs in with OAuth2 (spec: oauth2-sign-in, "A local run signs in the same way").

oauth2-tokens design decision 10; issue 88, C7. The project reads the POS package's stream
"invoices" and writes its operation "prices" through the connection `shop-pos`; the package,
in the project's `src` with its distribution's metadata, makes only signed-in calls to the POS's
web API, a local server here, and notes what its call was given of each sign-in field. The
command line signs in in its own process at a stub token address, with the local file's values,
and hands the connector only the access token.
"""

import json
import secrets
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast

import pytest
from token_address_kit import TokenAddress, TokenHandler, TokenServer

from fcon_cli import delivering
from fcon_cli.problems import ProblemError
from fcon_cli.project.findings import Report
from fcon_cli.project.layout import importing, load
from fcon_sdk import import_declarations
from fcon_sdk.changes import Change, ChangeBlock
from fcon_sdk.core.sending import outcomes_of
from fcon_sdk.values import Partition

type Fcon = Callable[..., tuple[int, str]]  # the `fcon` fixture (conftest.py)

ACCESS_TOKEN = "acc3ss-t0k3n-0f-the-p0s"
CLIENT_SECRET = "cl13nt-s3cr3t"
REFRESH_TOKEN = "r3fr3sh-t0k3n"
FLOW_MODULE = "src/shop_flows/orders_sync.py"

POS_PACKAGE = """
import json
from pathlib import Path

import fcon_sdk as fc
from fcon_sdk.kit import Capabilities, ConnectorPackage, OAuth2, Operation, Stream

NOTES = Path(%(notes)r)


class PosConnection(fc.Settings):
    token_url: str = "https://pos.example.test/oauth/token"
    base_url: str = "https://pos.example.test/api"
    client_id: str
    client_secret: fc.Secret = fc.Secret("client-secret")
    refresh_token: fc.Secret = fc.Secret("refresh-token")


def _noted(ctx):
    given = {}
    for each in type(ctx.settings).setting_fields:
        value = vars(ctx.settings).get(each.name)
        given[each.name] = value.reveal() if isinstance(value, fc.Secret) else value
    NOTES.write_text(json.dumps(given), encoding="utf-8")


class Invoices(fc.Source):
    def read(self, ctx, pos, partition=None):
        _noted(ctx)
        answer = ctx.http.signed_in("GET", ctx.settings.base_url + "/invoices")
        yield fc.Block([{"invoice_id": "1", "status": answer.status}], last=True)


class Echoes(fc.Source):
    def read(self, ctx, pos, partition=None):
        answer = ctx.http.signed_in("GET", ctx.settings.base_url + "/echo")
        raise RuntimeError("the POS answered " + answer.body.decode())


class Prices(fc.Destination):
    repeat_safe = "update_by_key"

    def write_each(self, ctx, change):
        ctx.http.signed_in("PUT", ctx.settings.base_url + "/items/" + change.key, body=b"{}")
        return fc.Outcome("applied")


package = ConnectorPackage(
    "fcon-connector-pos",
    system="POS",
    connection=PosConnection,
    capabilities=Capabilities(read_modes=("full",), repeat_safe="update_by_key"),
    streams=[
        Stream("invoices", Invoices, key="invoice_id", change=fc.Full()),
        Stream("echoes", Echoes, key="invoice_id", change=fc.Full()),
    ],
    operations=[Operation("prices", Prices, key="sku")],
    sign_in=OAuth2(
        grant="refresh_token",
        token_url="token_url",
        client_id="client_id",
        client_secret="client_secret",
        refresh_token="refresh_token",
        client_auth="body",
        base_url="base_url",
        auth_scheme="Zoho-oauthtoken",
    ),
)
"""

FLOWS = '''"""The shop's invoices from its POS, read locally."""
import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination
from %(pos)s import package as pos

invoices = fc.Dataset("invoices", source=pos.stream("invoices", connection="shop-pos"))
flow = fc.Flow("invoices-in", invoices, to=[MemoryDestination("copies")])
prices = fc.Flow("prices-out", invoices, to=[pos.operation("prices", connection="shop-pos")])
echoes = fc.Dataset("echoes", source=pos.stream("echoes", connection="shop-pos"))
echoed = fc.Flow("echoes-in", echoes, to=[MemoryDestination("echoed")])
'''


class _Api(ThreadingHTTPServer):
    """The POS's web API: it keeps each call's Authorization header."""

    authorizations: list[str | None]


class _Answers(BaseHTTPRequestHandler):
    """Answers every call 200; a call to `/api/echo` with the Authorization header it was sent."""

    def _answer(self) -> None:
        authorization = self.headers.get("Authorization")
        cast(_Api, self.server).authorizations.append(authorization)
        body = (authorization or "").encode() if self.path.endswith("/echo") else b""
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: V105  # http.server calls it
        self._answer()

    def do_PUT(self) -> None:  # noqa: V105  # http.server calls it
        self._answer()

    def log_message(self, format: str, *args: object) -> None:  # the base class's name
        """Keeps the test's output quiet."""


def _serving[Server: ThreadingHTTPServer](server: Server) -> Iterator[Server]:
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def api() -> Iterator[_Api]:
    server = _Api(("127.0.0.1", 0), _Answers)
    server.authorizations = []
    yield from _serving(server)


@pytest.fixture
def token_address() -> Iterator[TokenAddress]:
    server = TokenServer(("127.0.0.1", 0), TokenHandler)
    server.reset()
    address = TokenAddress(server)
    address.answers(body={"access_token": ACCESS_TOKEN, "expires_in": 3600})
    for _ in _serving(server):
        yield address


@pytest.fixture
def shop(project: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The project reading the POS package's invoices, the package in its `src`; sign-ins over http allowed."""
    pos = f"pos_{secrets.token_hex(4)}"
    (project / "src" / f"{pos}.py").write_text(POS_PACKAGE % {"notes": str(project / "notes.json")}, encoding="utf-8")
    info = project / "src" / "fcon_connector_pos-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: fcon-connector-pos\nVersion: 1.0\n", encoding="utf-8")
    (project / FLOW_MODULE).write_text(FLOWS % {"pos": pos}, encoding="utf-8")
    monkeypatch.setenv("FCON_SIGN_IN_ALLOW_HTTP", "true")
    return project


def local_settings(shop: Path, token_address: TokenAddress, api: _Api, *, with_secrets: bool = True) -> None:
    """The local file: the POS's addresses and client id for the read and the write, and the sign-in's secrets."""
    base = f"http://127.0.0.1:{api.server_address[1]}/api"
    side = f'token_url = "{token_address.url}"\nbase_url = "{base}"\nclient_id = "shop-client"\n'
    text = f"[settings.invoices]\n{side}\n[settings.prices]\n{side}\n[settings.echoes]\n{side}\n"
    if with_secrets:
        text += f'[secrets]\nclient-secret = "{CLIENT_SECRET}"\nrefresh-token = "{REFRESH_TOKEN}"\n'
    (shop / "fcon.local.toml").write_text(text, encoding="utf-8")


def noted(shop: Path) -> dict[str, object]:
    return json.loads((shop / "notes.json").read_text(encoding="utf-8"))


def test_a_local_run_signs_in_with_the_local_secrets(shop: Path, token_address: TokenAddress, api: _Api, fcon: Fcon):
    local_settings(shop, token_address, api)

    code, output = fcon("run", "invoices-in")

    assert code == 0, output
    [asked] = token_address.received
    assert (asked.form["refresh_token"], asked.form["client_secret"]) == ([REFRESH_TOKEN], [CLIENT_SECRET])


def test_a_local_runs_read_calls_with_the_access_token(shop: Path, token_address: TokenAddress, api: _Api, fcon: Fcon):
    local_settings(shop, token_address, api)

    fcon("run", "invoices-in")

    assert api.authorizations == [f"Zoho-oauthtoken {ACCESS_TOKEN}"]


def test_a_local_runs_read_is_never_given_the_sign_ins_fields(
    shop: Path, token_address: TokenAddress, api: _Api, fcon: Fcon
):
    local_settings(shop, token_address, api)

    fcon("run", "invoices-in")

    given = noted(shop)
    assert [given[name] for name in ("token_url", "client_id", "client_secret", "refresh_token")] == [
        "https://pos.example.test/oauth/token",  # the code's default: the local value is the sign-in's alone
        None,
        None,
        None,
    ]


def test_a_local_run_never_prints_the_access_token(shop: Path, token_address: TokenAddress, api: _Api, fcon: Fcon):
    local_settings(shop, token_address, api)

    code, output = fcon("run", "echoes-in")

    assert (code, "the POS answered Zoho-oauthtoken" in output, ACCESS_TOKEN in output) == (1, True, False)


def test_a_deliverys_sender_masks_the_access_token(shop: Path, token_address: TokenAddress, api: _Api):
    local_settings(shop, token_address, api)
    sender = delivering.load_sender(shop, "shop-flows.prices", {"FCON_SIGN_IN_ALLOW_HTTP": "true"})

    assert ACCESS_TOKEN not in sender.mask.text(f"the POS refused Zoho-oauthtoken {ACCESS_TOKEN}")


def test_a_refused_sign_in_stops_the_run_before_it_reads(
    shop: Path, token_address: TokenAddress, api: _Api, fcon: Fcon
):
    local_settings(shop, token_address, api)
    token_address.answers(400, {"error": "invalid_client"})

    code, output = fcon("run", "invoices-in")

    assert (code, api.authorizations) == (1, [])
    assert "sign-in failed: the client is not accepted" in output and "ran the flow" not in output


def test_a_sign_in_without_its_secrets_stops_the_run_before_any_call(
    shop: Path, token_address: TokenAddress, api: _Api, fcon: Fcon
):
    local_settings(shop, token_address, api, with_secrets=False)

    code, output = fcon("run", "invoices-in")

    assert (code, token_address.received) == (1, [])
    assert "sign-in failed: the client secret and refresh token aren't set" in output


def test_a_busy_token_address_stops_the_run(shop: Path, token_address: TokenAddress, api: _Api, fcon: Fcon):
    local_settings(shop, token_address, api)
    token_address.answers(503, {})

    code, output = fcon("run", "invoices-in")

    assert (code, api.authorizations) == (1, [])
    assert "sign-in failed: the token address could not give a token now" in output


def test_a_plain_http_token_address_is_refused_without_the_development_setting(
    shop: Path, token_address: TokenAddress, api: _Api, fcon: Fcon, monkeypatch: pytest.MonkeyPatch
):
    local_settings(shop, token_address, api)
    monkeypatch.delenv("FCON_SIGN_IN_ALLOW_HTTP")

    code, output = fcon("run", "invoices-in")

    assert (code, token_address.received) == (1, [])
    assert "sign-in failed: the token address must use https" in output


def test_a_development_setting_other_than_true_or_false_is_a_problem(
    shop: Path, token_address: TokenAddress, api: _Api, fcon: Fcon, monkeypatch: pytest.MonkeyPatch
):
    local_settings(shop, token_address, api)
    monkeypatch.setenv("FCON_SIGN_IN_ALLOW_HTTP", "yes")

    code, output = fcon("run", "invoices-in")

    assert code != 0 and "FCON_SIGN_IN_ALLOW_HTTP" in output and token_address.received == []


def _block() -> ChangeBlock:
    change = Change("SKU-1#0", "upsert", "SKU-1", {"sku": "SKU-1"}, "k")
    return ChangeBlock("d", 0, Partition({}), "changes", "d:0", (change,))


def test_a_deliverys_destination_calls_with_the_access_token(shop: Path, token_address: TokenAddress, api: _Api):
    local_settings(shop, token_address, api)
    sender = delivering.load_sender(shop, "shop-flows.prices", {"FCON_SIGN_IN_ALLOW_HTTP": "true"})

    outcomes_of(sender.destination, sender.ctx, _block(), reversing=False)

    assert api.authorizations == [f"Zoho-oauthtoken {ACCESS_TOKEN}"]


def test_a_deliverys_failed_sign_in_is_a_problem(shop: Path, token_address: TokenAddress, api: _Api):
    local_settings(shop, token_address, api, with_secrets=False)

    with pytest.raises(ProblemError, match="sign-in failed: the client secret and refresh token aren't set"):
        delivering.load_sender(shop, "shop-flows.prices", {"FCON_SIGN_IN_ALLOW_HTTP": "true"})


def test_a_destination_that_signs_in_no_way_has_no_sign_in(shop: Path):
    project = load(shop, Report("test"))
    with importing(project):
        route = import_declarations(project.module).flows[0].routes[0]

    sender = delivering._sender(project, route.local_name, route.connector, {})  # pyright: ignore[reportPrivateUsage]

    with pytest.raises(Exception, match="signs in no way"):
        sender.ctx.http.signed_in("GET", "https://pos.example.test/api/items")
