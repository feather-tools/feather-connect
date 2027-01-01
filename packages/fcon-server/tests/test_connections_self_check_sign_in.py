"""Testing a connection whose package signs in with OAuth2 signs each set side in first (spec: oauth2-sign-in, connections).

oauth2-tokens design decision 10; issue 88, A14. The flow package reads the POS package's stream
"invoices" and writes its operation "prices" through `shop-pos`; the POS package, installed beside
it, signs in by refresh token and checks each side with a signed-in call to the POS's web API, a
local server here. Before the host starts, each set side gets its token through the shared token
service, at a stub token address, which leaves the side's token row; a side not set is skipped
before any call; a failed sign-in is the side's failed line; the host is handed only the access
tokens; both sides signing in with one client id are warned about, unless the package has its
write side sign in with the read side's client by design (issue 218).
"""

import logging
import secrets
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast

import pytest
from connections_kit import KEY_TEXT, REASON
from token_address_kit import TokenAddress

from fcon_sdk.boundary.self_check import CheckLine
from fcon_server.connections.changing import Target, set_secret, set_setting
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.connections.self_check import SAME_CLIENT_ID
from fcon_server.connections.testing import run_connection_test
from fcon_server.connections.viewing import show_connection
from fcon_server.store.context import Context
from fcon_server.store.tables import CONNECTION_TEST_REQUEST
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role
from fcon_server.worker.connection_tests import claim_test, run_test_request
from fcon_server.worker.hosts import HostedCode

pytestmark = pytest.mark.database

KEY = EncryptionKey(KEY_TEXT)
POS = "shop-pos"
READ_TOKEN, WRITE_TOKEN = "r34d-acc3ss-t0k3n", "wr1te-acc3ss-t0k3n"
CLIENT_SECRET = "cl13nt-s3cr3t"
REFUSED = "sign-in failed: the client is not accepted. Fix the connection's secrets"
NOT_SET_CLIENT_ID = "sign-in failed: the client id isn't set. Fix the connection's settings"

POS_PACKAGE = """
import fcon_sdk as fc
from fcon_sdk.kit import Capabilities, ConnectorPackage, OAuth2, Operation, Stream


class PosConnection(fc.Settings):
    token_url: str = "https://pos.example.test/oauth/token"
    base_url: str = "https://pos.example.test/api"
    client_id: str
    client_secret: fc.Secret = fc.Secret("client-secret")
    refresh_token: fc.Secret = fc.Secret("refresh-token")


def check(ctx):
    answer = ctx.http.signed_in("GET", ctx.settings.base_url + "/organizations")
    if answer.status != 200:
        raise fc.Fail("the POS answered " + str(answer.status))


class Invoices(fc.Source):
    def read(self, ctx, pos, partition=None):
        yield fc.Block([{"invoice_id": "1"}], last=True)


class Prices(fc.Destination):
    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def write_each(self, ctx, change):
        raise AssertionError("the self-check never writes")


package = ConnectorPackage(
    "fcon-connector-pos",
    system="POS",
    connection=PosConnection,
    check=check,
    capabilities=Capabilities(read_modes=("full",), repeat_safe="update_by_key"),
    streams=[Stream("invoices", Invoices, key="invoice_id", change=fc.Full())],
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

# The POS package whose write side signs in with the read side's client unless given its own (issue 218).
ONE_CLIENT_PACKAGE = POS_PACKAGE.replace(
    'auth_scheme="Shop-oauthtoken",', 'auth_scheme="Shop-oauthtoken",\n        write_uses_read_client=True,'
)

FLOWS = """
import fcon_sdk as fc
from %(pos)s import package as pos

invoices = fc.Dataset("invoices", source=pos.stream("invoices", connection="shop-pos"))
flow = fc.Flow("invoices-to-pos", invoices, to=[pos.operation("prices", connection="shop-pos")])
"""


class _Api(ThreadingHTTPServer):
    """The POS's web API: it keeps each call's Authorization header, and accepts only the tokens the test gave."""

    authorizations: list[str | None]


class _Answers(BaseHTTPRequestHandler):
    """Answers 200 to a call with a token the stub token address gave, else 403."""

    def do_GET(self) -> None:  # noqa: V105  # http.server calls it
        said = self.headers.get("Authorization")
        cast(_Api, self.server).authorizations.append(said)
        accepted = said in (f"Shop-oauthtoken {READ_TOKEN}", f"Shop-oauthtoken {WRITE_TOKEN}")
        self.send_response(200 if accepted else 403)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:  # the base class's name
        """Keeps the test's output quiet."""


@pytest.fixture(scope="module")
def api_server() -> Iterator[_Api]:
    server = _Api(("127.0.0.1", 0), _Answers)
    server.authorizations = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def api(api_server: _Api) -> _Api:
    api_server.authorizations.clear()
    return api_server


@dataclass(frozen=True)
class Row:
    side: str
    has_token: bool
    failure: str | None


_ROWS = """
    SELECT side, token_id IS NOT NULL AS has_token, failure FROM fcon.connection_token
    WHERE tenant_id = %(tenant_id)s AND connection = %(connection)s ORDER BY side
"""


@dataclass
class Shop:
    """The flow package recorded with the POS package beside it, and what the tests do with them."""

    store: Store
    tenant: Context
    code: HostedCode
    token_address: TokenAddress
    api: _Api

    def operator(self) -> Caller:
        return Caller(replace(self.tenant, reason=REASON), Role.OPERATOR)

    def set_side(self, side: str, refresh_token: str, client_id: str = "shop-client") -> None:
        """Sets the side to sign in at the stub token address, with its own refresh token, and call the POS's web API."""
        address = f"http://127.0.0.1:{self.api.server_address[1]}"
        for name, value in (("token_url", self.token_address.url), ("base_url", address), ("client_id", client_id)):
            set_setting(self.store, self.operator(), Target(POS, f"{side}.{name}"), value)
        for name, value in (("client-secret", CLIENT_SECRET), ("refresh-token", refresh_token)):
            set_secret(self.store, self.operator(), Target(POS, f"{side}.{name}"), value, key=KEY)

    def rows(self) -> list[tuple[str, bool, str | None]]:
        """Each side's token row: its side, whether it holds a token, its last failure."""
        with self.store.transaction(self.tenant) as tx:
            return [(row.side, row.has_token, row.failure) for row in tx.fetch_all(Row, _ROWS, {"connection": POS})]

    def test(self) -> tuple[str, tuple[CheckLine, ...]]:
        ending = run_connection_test(self.store, self.operator(), POS, self.code, KEY, allow_http=True)
        return ending.outcome, ending.lines


@pytest.fixture
def shop(
    request: pytest.FixtureRequest,
    store: Store,
    tenant: Context,
    record_package: Callable[[str], HostedCode],
    tmp_path: Path,
    token_address: TokenAddress,
    api: _Api,
) -> Shop:
    pos = f"pos_{secrets.token_hex(4)}"
    package = cast(str, getattr(request, "param", POS_PACKAGE))
    (tmp_path / f"{pos}.py").write_text(package, encoding="utf-8")
    info = tmp_path / "fcon_connector_pos-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: fcon-connector-pos\nVersion: 1.0\n", encoding="utf-8")
    (info / "entry_points.txt").write_text(f"[fcon.connectors]\npos = {pos}:package\n", encoding="utf-8")
    return Shop(store, tenant, record_package(FLOWS % {"pos": pos}), token_address, api)


def gives(token_address: TokenAddress, *tokens: str) -> None:
    """The stub token address gives each token in turn, one per call."""
    given = iter(tokens)
    token_address.server.before_answer = lambda: token_address.answers(
        body={"access_token": next(given), "expires_in": 3600}
    )


def test_each_set_side_signs_in_before_the_check(shop: Shop, token_address: TokenAddress, api: _Api):
    shop.set_side("read", "r34d-r3fr3sh")
    shop.set_side("write", "wr1te-r3fr3sh")
    gives(token_address, READ_TOKEN, WRITE_TOKEN)

    outcome, lines = shop.test()

    assert (outcome, lines[:2]) == ("ok", (CheckLine("side", "read", "ok"), CheckLine("side", "write", "ok")))
    assert sorted(cast(list[str], api.authorizations)) == [
        f"Shop-oauthtoken {READ_TOKEN}",
        f"Shop-oauthtoken {WRITE_TOKEN}",
    ]


def test_a_sides_sign_in_leaves_its_token_for_the_next_task(shop: Shop, token_address: TokenAddress):
    shop.set_side("read", "r34d-r3fr3sh")
    gives(token_address, READ_TOKEN)

    shop.test()

    assert shop.rows() == [("read", True, None)]


def test_a_side_not_set_is_skipped_before_any_call(shop: Shop, token_address: TokenAddress):
    shop.set_side("read", "r34d-r3fr3sh")
    gives(token_address, READ_TOKEN)

    outcome, lines = shop.test()

    assert (outcome, lines[1], len(token_address.received)) == ("ok", CheckLine("side", "write", "not_configured"), 1)


def test_a_side_set_only_by_its_sign_in_secrets_is_signed_in_not_skipped(shop: Shop):
    for name, value in (("client-secret", CLIENT_SECRET), ("refresh-token", "r34d-r3fr3sh")):
        set_secret(shop.store, shop.operator(), Target(POS, f"read.{name}"), value, key=KEY)

    _outcome, lines = shop.test()

    assert lines[0] == CheckLine("side", "read", "failed", NOT_SET_CLIENT_ID)


def test_the_self_check_warns_of_no_sign_in_secret_left_out(
    shop: Shop, token_address: TokenAddress, caplog: pytest.LogCaptureFixture
):
    shop.set_side("read", "r34d-r3fr3sh")
    gives(token_address, READ_TOKEN)

    with caplog.at_level(logging.WARNING, logger="fcon.worker"):
        shop.test()

    assert [each.getMessage() for each in caplog.records if each.name == "fcon.worker"] == []


def test_a_refused_sign_in_is_the_sides_failed_line(shop: Shop, token_address: TokenAddress, api: _Api):
    shop.set_side("read", "r34d-r3fr3sh")
    token_address.answers(400, {"error": "invalid_client"})

    outcome, lines = shop.test()

    assert (outcome, lines[0], api.authorizations) == ("failed", CheckLine("side", "read", "failed", REFUSED), [])


def test_a_refused_sign_in_is_recorded_on_the_sides_row(shop: Shop, token_address: TokenAddress):
    shop.set_side("read", "r34d-r3fr3sh")
    token_address.answers(400, {"error": "invalid_client"})

    shop.test()

    assert shop.rows() == [("read", False, "invalid_client")]


def test_a_token_address_that_asks_to_wait_fails_the_sides_line_saying_when_to_test_again(
    shop: Shop, token_address: TokenAddress
):
    shop.set_side("read", "r34d-r3fr3sh")
    token_address.answers(503, {}, **{"Retry-After": "120"})

    _outcome, lines = shop.test()

    assert lines[0].outcome == "failed" and "test again in" in str(lines[0].reason)


def test_both_sides_signing_in_with_one_client_id_are_warned_about(shop: Shop, token_address: TokenAddress):
    shop.set_side("read", "r34d-r3fr3sh")
    shop.set_side("write", "wr1te-r3fr3sh")
    gives(token_address, READ_TOKEN, WRITE_TOKEN)

    outcome, lines = shop.test()

    assert (outcome, lines[-1]) == ("ok", SAME_CLIENT_ID)


@pytest.mark.parametrize("shop", [ONE_CLIENT_PACKAGE], indirect=True, ids=["one-client-by-design"])
def test_one_client_by_the_packages_choice_is_not_warned_about(shop: Shop, token_address: TokenAddress):
    shop.set_side("read", "r34d-r3fr3sh")
    shop.set_side("write", "wr1te-r3fr3sh")
    gives(token_address, READ_TOKEN, WRITE_TOKEN)

    _outcome, lines = shop.test()

    assert [line for line in lines if line.part == "warning"] == []


def test_sides_with_their_own_client_ids_are_not_warned_about(shop: Shop, token_address: TokenAddress):
    shop.set_side("read", "r34d-r3fr3sh", client_id="shop-reader")
    shop.set_side("write", "wr1te-r3fr3sh", client_id="shop-writer")
    gives(token_address, READ_TOKEN, WRITE_TOKEN)

    _outcome, lines = shop.test()

    assert [line for line in lines if line.part == "warning"] == []


def test_a_workers_test_signs_in_with_the_workers_development_setting(shop: Shop, token_address: TokenAddress):
    shop.set_side("read", "r34d-r3fr3sh")
    gives(token_address, READ_TOKEN)
    hosted = shop.code.hosted
    with shop.store.transaction(shop.tenant) as tx:
        asked = {"connection": POS, "package": hosted.package, "version": hosted.version, "state": "queued"}
        tx.insert(CONNECTION_TEST_REQUEST, asked)
    claimed = claim_test(shop.store, replace(shop.tenant, actor="system:worker"), (hosted,))
    assert claimed is not None

    run_test_request(shop.store, replace(shop.tenant, actor="system:worker"), claimed, shop.code, KEY, allow_http=True)

    last = show_connection(shop.store, shop.operator(), POS).last_test
    assert last is not None and (last.is_ok, len(token_address.received)) == (True, 1)
