"""The ERP package whose write side signs in with the read side's client unless given its own, for the tests of issue 218.

Imported by name (pytest's `pythonpath`). `shop` records shop-flows, whose sales are posted through
the ERP package's operation on the write side of "shop-erp"; `given_erp` records it and sets the
read side in full and the write side's addresses only, as an operator does.
"""

from typing import Any

from connections_kit import KEY_TEXT, operator, recorder

import fcon_sdk as fc
from fcon_sdk.kit import OAuth2
from fcon_server.catalog.definitions import PackageDefinitions, read_definitions
from fcon_server.catalog.recording import record
from fcon_server.connections.changing import Target, set_secret, set_setting
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

KEY = EncryptionKey(KEY_TEXT)
ERP = "shop-erp"
TOKEN_URL = "https://erp.example.test/oauth/token"
OTHER_TOKEN_URL = "https://other.example.test/oauth/token"
BASE_URL = "https://erp.example.test/api"
READ_CLIENT = "erp-client"
READ_SECRET = "r34d-cl13nt-s3cr3t"
WRITE_CLIENT = "erp-poster"
WRITE_SECRET = "wr1t3-cl13nt-s3cr3t"


class ErpConnection(fc.Settings):
    """What an operator sets for a side of the ERP: its addresses and its client, none given by the code."""

    token_url: str | None = None
    base_url: str | None = None
    client_id: str | None = None
    client_secret: fc.Secret = fc.Secret("client-secret")


class ErpWithClient(ErpConnection):
    """The ERP's connection whose code gives a client id."""

    client_id: str | None = "code-client"


class ErpWithSecretClient(ErpConnection):
    """The ERP's connection whose client id is kept as a secret."""

    client_id: fc.Secret = fc.Secret("client-id")  # pyright: ignore[reportIncompatibleVariableOverride] - the test's variant


def declared(*, write_uses_read_client: bool = True) -> OAuth2:
    """The ERP package's sign-in by client credentials, its write side taking the read side's client unless told not to."""
    return OAuth2(
        grant="client_credentials",
        token_url="token_url",
        client_id="client_id",
        client_secret="client_secret",
        base_url="base_url",
        write_uses_read_client=write_uses_read_client,
    )


def connector(sign_in: OAuth2, connection: type[fc.Settings]) -> dict[str, Any]:
    """The ERP package's sales operation on the write side of "shop-erp", as the kit writes it."""
    return {
        "class": "erp.PostSales",
        "described": {},
        "settings_schema": sign_in.marked(connection.schema()),
        "connection": ERP,
        "side": "write",
        "sign_in": sign_in.as_json(),
    }


def shop(sign_in: OAuth2, connection: type[fc.Settings]) -> PackageDefinitions:
    """shop-flows, whose sales are posted through the ERP package's operation."""
    return read_definitions(
        {
            "package": "shop-flows",
            "version": "1.0",
            "routes": [{"name": "shop-flows.post-sales", "destination": connector(sign_in, connection)}],
        }
    )


def set_value(store: Store, context: Context, name: str, value: str) -> None:
    set_setting(store, operator(context), Target(ERP, name), value)


def set_secret_value(store: Store, context: Context, name: str, value: str) -> None:
    set_secret(store, operator(context), Target(ERP, name), value, key=KEY)


def set_addresses(store: Store, context: Context, side: str, token_url: str = TOKEN_URL) -> None:
    set_value(store, context, f"{side}.token_url", token_url)
    set_value(store, context, f"{side}.base_url", BASE_URL)


def given_erp(
    store: Store, context: Context, sign_in: OAuth2 | None = None, connection: type[fc.Settings] = ErpConnection
) -> None:
    """Records shop-flows and sets the read side in full and the write side's addresses only."""
    record(store, recorder(context), shop(sign_in or declared(), connection))
    set_addresses(store, context, "read")
    set_value(store, context, "read.client_id", READ_CLIENT)
    set_secret_value(store, context, "read.client-secret", READ_SECRET)
    set_addresses(store, context, "write")
