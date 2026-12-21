"""Seeing a connection that signs in with OAuth2: a Sign-in line per side that is set (spec: oauth2-sign-in; issue 88, UI checklist).

"shop-flows" reads the POS package's stream "invoices" through `shop-pos`, which signs in by
refresh token, and the till's through `shop-till`, which doesn't. Showing a connection gives each
set side of a connection that signs in with where its sign-in stands, read from its token row;
a side not set, and a connection that doesn't sign in, have none.
"""

from datetime import timedelta
from typing import Any

import pytest
from connections_kit import KEY_TEXT, developer, operator

import fcon_sdk as fc
from fcon_sdk.kit import OAuth2
from fcon_server.catalog.definitions import read_definitions
from fcon_server.catalog.recording import record
from fcon_server.connections.changing import Target, set_secret, set_setting
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.connections.sign_in_shown import ShownSignIn
from fcon_server.connections.viewing import show_connection
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.tables import CONNECTION_TOKEN
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

KEY = EncryptionKey(KEY_TEXT)
POS, TILL = "shop-pos", "shop-till"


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


def connector(connection: str, *, signs_in: bool) -> dict[str, Any]:
    """A source bound from a package's stream, on the read side of `connection`, signing in or not."""
    schema = SIGN_IN.marked(PosConnection.schema()) if signs_in else PosConnection.schema()
    written = {"class": "pos.Invoices", "described": {}, "settings_schema": schema, "connection": connection}
    return written | {"side": "read"} | ({"sign_in": SIGN_IN.as_json()} if signs_in else {})


@pytest.fixture
def shop(store: Store, tenant: Context) -> Context:
    """shop-flows recorded: its invoices through `shop-pos`, which signs in, and its sales through `shop-till`."""
    datasets = [
        {"name": "shop-flows.invoices", "key": ["id"], "source": connector(POS, signs_in=True)},
        {"name": "shop-flows.sales", "key": ["id"], "source": connector(TILL, signs_in=False)},
    ]
    record(
        store, developer(tenant), read_definitions({"package": "shop-flows", "version": "1.0", "datasets": datasets})
    )
    return tenant


def set_side(store: Store, tenant: Context, connection: str, side: str) -> None:
    set_setting(store, operator(tenant), Target(connection, f"{side}.client_id"), "shop-client")
    set_secret(store, operator(tenant), Target(connection, f"{side}.refresh-token"), f"{side}-r3fr3sh", key=KEY)


HOLDS_TOKEN = """
    UPDATE fcon.connection_token
    SET token_id = %(token_id)s, access_sealed = 'sealed', access_key_id = 'k', expires_at = %(expires_at)s
    WHERE tenant_id = %(tenant_id)s AND connection = 'shop-pos' AND side = %(side)s
"""


def holds_token(store: Store, tenant: Context, side: str, left: timedelta) -> None:
    """The side's token row holds a token with `left` to go."""
    with store.transaction(tenant) as tx:
        tx.insert_if_absent(CONNECTION_TOKEN, {"connection": POS, "side": side})
        tx.execute(HOLDS_TOKEN, {"side": side, "token_id": new_id(), "expires_at": store.clock.now() + left})


def test_each_set_side_of_a_connection_that_signs_in_has_its_sign_in(store: Store, shop: Context):
    set_side(store, shop, POS, "read")
    set_side(store, shop, POS, "write")
    holds_token(store, shop, "read", timedelta(hours=1))

    shown = show_connection(store, operator(shop), POS)

    assert [(each.side, each.state) for each in shown.sign_ins] == [("read", "signed_in"), ("write", "not_yet")]


def test_a_side_not_set_has_no_sign_in(store: Store, shop: Context):
    set_side(store, shop, POS, "write")

    assert show_connection(store, operator(shop), POS).sign_ins == (ShownSignIn("write", "not_yet"),)


def test_a_connection_that_does_not_sign_in_has_no_sign_in(store: Store, shop: Context):
    set_side(store, shop, TILL, "read")

    assert show_connection(store, operator(shop), TILL).sign_ins == ()
