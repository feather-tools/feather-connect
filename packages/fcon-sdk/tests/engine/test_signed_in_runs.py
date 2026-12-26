"""A run in memory of a connector whose package signs in with OAuth2 (oauth2-tokens design decisions 6 and 10; issue 88, C7).

The in-memory engine runs `fcon run`'s flows and a flow's tests. Each connector's `ctx` has the
shared web client, `ctx.http`; one given a sign-in (`EngineSettings.sign_ins`, by dataset or route
name) makes signed-in calls with its access token. A connector bound from a package that signs in
never holds the sign-in's fields but its base address, whatever values and secrets the run has:
the command line signs in for it and hands it only the access token.
"""

import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast

import pytest

import fcon_sdk as fc
from fcon_sdk.boundary.signing_in import SignIn
from fcon_sdk.changes import Record
from fcon_sdk.engine import ControlledClock, EngineSettings, MemoryEngine
from fcon_sdk.engine.context import RunContext, context_for
from fcon_sdk.kit import Capabilities, ConnectorPackage, OAuth2, Stream
from fcon_sdk.testing import MemoryDestination

POS = "fcon-connector-pos"
TOKEN = "acc3ss-t0k3n"


class PosConnection(fc.Settings):
    """A side of a POS: its addresses, its client details, its refresh token."""

    token_url: str = "https://pos.example.test/oauth/token"
    base_url: str = "https://pos.example.test/api"
    client_id: str
    client_secret: fc.Secret = fc.Secret("client-secret")
    refresh_token: fc.Secret = fc.Secret("refresh-token")


class Invoices(fc.Source):
    """The POS's invoices, read with one signed-in call; each holds the answer's status and the sign-in's fields it was given."""

    def read(
        self, ctx: fc.Context, pos: fc.Position | None, partition: fc.Partition | None = None
    ) -> Iterator[fc.Block]:
        settings = cast(PosConnection, ctx.settings)
        answer = cast(RunContext, ctx).http.signed_in("GET", settings.base_url + "/invoices")
        given = sorted(name for name in ("client_id", "client_secret", "refresh_token") if name in vars(settings))
        yield fc.Block([{"invoice_id": "1", "status": answer.status, "given": ",".join(given)}], last=True)


PACKAGE = ConnectorPackage(
    POS,
    system="POS",
    connection=PosConnection,
    capabilities=Capabilities(read_modes=("full",)),
    streams=[Stream("invoices", Invoices, key="invoice_id", change=fc.Full())],
    sign_in=OAuth2(
        grant="refresh_token",
        token_url="token_url",
        client_id="client_id",
        client_secret="client_secret",
        refresh_token="refresh_token",
        base_url="base_url",
        auth_scheme="Zoho-oauthtoken",
    ),
)


class _Api(ThreadingHTTPServer):
    """The POS's web API: it keeps each call's Authorization header."""

    authorizations: list[str | None]


class _Answers(BaseHTTPRequestHandler):
    """Answers every call 200."""

    def do_GET(self) -> None:  # noqa: V105  # http.server calls it
        cast(_Api, self.server).authorizations.append(self.headers.get("Authorization"))
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:  # the base class's name
        """Keeps the test's output quiet."""


@pytest.fixture
def api() -> Iterator[_Api]:
    server = _Api(("127.0.0.1", 0), _Answers)
    server.authorizations = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The POS package's distribution, as installing it would leave it on the path."""
    info = tmp_path / "fcon_connector_pos-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {POS}\nVersion: 1.0\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))  # pyright: ignore[reportUnknownMemberType] - pytest leaves path untyped


def _address(api: _Api) -> str:
    return f"http://127.0.0.1:{api.server_address[1]}"


def _flow() -> fc.Flow:
    invoices = fc.Dataset("invoices", source=PACKAGE.stream("invoices", connection="shop-pos"))
    return fc.Flow("invoices-in", invoices, to=[MemoryDestination("copies")])


def test_a_connectors_context_has_the_shared_web_client():
    ctx = context_for(MemoryDestination("copies"), "copies", ControlledClock(), {}, {})

    with pytest.raises(fc.FlowCodeError, match="signs in no way"):
        ctx.http.signed_in("GET", "https://pos.example.test/api/invoices")


@pytest.mark.usefixtures("installed")
def test_a_run_signed_in_calls_with_the_access_token_it_was_given(api: _Api):
    values = {"invoices": {"base_url": _address(api) + "/api"}}
    sign_in = SignIn(TOKEN, "Zoho-oauthtoken", _address(api), allow_http=True)
    engine = MemoryEngine(settings=EngineSettings(values=values, sign_ins={"invoices": sign_in}))

    result = engine.run(_flow())

    assert (result.read_failure, api.authorizations) == (None, [f"Zoho-oauthtoken {TOKEN}"])


@pytest.mark.usefixtures("installed")
def test_a_connector_that_signs_in_is_never_given_the_sign_ins_fields(api: _Api):
    values = {"invoices": {"base_url": _address(api) + "/api", "client_id": "shop-client"}}
    secrets = {"client-secret": "cl13nt-s3cr3t", "refresh-token": "r3fr3sh-t0k3n"}
    sign_in = SignIn(TOKEN, "Zoho-oauthtoken", _address(api), allow_http=True)
    engine = MemoryEngine(settings=EngineSettings(values=values, secrets=secrets, sign_ins={"invoices": sign_in}))

    result = engine.run(_flow())

    assert [cast(Record, change.record)["given"] for change in result.received("copies")] == [""]
