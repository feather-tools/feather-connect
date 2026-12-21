"""`fcon connections show` of a connection that signs in with OAuth2: one Sign-in line per set side (issue 88, UI checklist item 7).

"shop-flows" reads the POS package's stream "invoices" through `shop-pos`, which signs in by
refresh token. `show` prints, for each side set, "Sign-in (<side> side): <words>", the words the
connection's page uses, its time to the minute in UTC as the commands print times.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import fcon_sdk as fc
from fcon_sdk.kit import OAuth2
from fcon_server.catalog.definitions import read_definitions
from fcon_server.catalog.recording import record
from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.migrate import upgrade
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.tables import CONNECTION_TOKEN
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role

pytestmark = pytest.mark.database

type Fcon = Callable[..., tuple[int, str]]  # the `fcon` fixture (conftest.py)

DEFAULT = Context("default", "system:test", "test-1")
POS = "shop-pos"
REASON = "the shop's POS"


class PosConnection(fc.Settings):
    """A side of a POS: its addresses, its client details, its refresh token."""

    base_url: str = "https://pos.example.test/api"
    token_url: str = "https://pos.example.test/oauth/token"
    client_id: str = "shop-client"
    client_secret: fc.Secret = fc.Secret("client-secret")
    refresh_token: fc.Secret = fc.Secret("refresh-token")


SIGN_IN = OAuth2(
    grant="refresh_token",
    token_url="token_url",
    client_id="client_id",
    client_secret="client_secret",
    refresh_token="refresh_token",
    base_url="base_url",
)


@pytest.fixture
def store(empty_database_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Store:
    """An upgraded database of the test's own where shop-flows 1.0 is recorded."""
    upgrade(empty_database_url, SystemClock())
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FCON_DATABASE_URL", empty_database_url)
    store = Store(OneConnectionEach(empty_database_url, "fcon-test"), SystemClock(), new_id)
    schema = SIGN_IN.marked(PosConnection.schema())
    source = {"class": "pos.Invoices", "described": {}, "settings_schema": schema, "connection": POS, "side": "read"}
    datasets = [{"name": "shop-flows.invoices", "key": ["id"], "source": source | {"sign_in": SIGN_IN.as_json()}}]
    definitions = read_definitions({"package": "shop-flows", "version": "1.0", "datasets": datasets})
    record(store, Caller(DEFAULT, Role.DEVELOPER), definitions)
    return store


# The read side's token row holds a token good until `expires_at`, as the token service would leave it.
HOLDS_TOKEN = """
    UPDATE fcon.connection_token
    SET token_id = %(token_id)s, access_sealed = 'sealed', access_key_id = 'k', expires_at = %(expires_at)s
    WHERE tenant_id = %(tenant_id)s AND connection = 'shop-pos' AND side = 'read'
"""


def sign_in_lines(output: str) -> list[str]:
    return [line for line in output.splitlines() if line.startswith("Sign-in")]


def test_show_prints_a_sign_in_line_for_each_set_side(store: Store, fcon: Fcon):
    fcon("connections", "set", POS, "read.client_id", "shop-client", "--reason", REASON)
    expires_at = datetime.now(UTC) + timedelta(hours=1)
    with store.transaction(DEFAULT) as tx:
        tx.insert_if_absent(CONNECTION_TOKEN, {"connection": POS, "side": "read"})
        tx.execute(HOLDS_TOKEN, {"token_id": new_id(), "expires_at": expires_at})

    code, output = fcon("connections", "show", POS)

    assert (code, sign_in_lines(output)) == (
        0,
        [f"Sign-in (read side): signed in until {expires_at:%Y-%m-%d %H:%M} UTC"],
    )
