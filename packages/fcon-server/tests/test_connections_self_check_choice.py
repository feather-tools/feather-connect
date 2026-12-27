"""Testing a connection whose operator chose how each side signs in (spec: sign-in-choice, connections; R13.1).

Each set side is signed in by its kind before the host starts; one part set is its failed line; one
not set is skipped; both sides signing in with one key, or as one user, are warned about.
"""

import secrets
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from choice_host_kit import FLOWS, WebApi, install, serving
from choice_kit import CLIENT_SECRET, SHOP_API, SHOP_KEY, SHOP_PASSWORD
from connections_kit import KEY_TEXT, REASON
from token_address_kit import TokenAddress

from fcon_sdk.boundary.self_check import CheckLine
from fcon_server.connections.changing import Target, set_secret, set_setting
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.connections.self_check import SAME_CLIENT_ID, SHARED_CREDENTIALS
from fcon_server.connections.testing import run_connection_test
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role
from fcon_server.worker.hosts import HostedCode

pytestmark = pytest.mark.database

KEY = EncryptionKey(KEY_TEXT)
READ_OK, WRITE_OK = CheckLine("side", "read", "ok"), CheckLine("side", "write", "ok")


@dataclass
class Shop:
    """The connection "shop-api", set and tested as an operator does."""

    store: Store
    tenant: Context
    code: HostedCode
    api: WebApi

    def operator(self) -> Caller:
        return Caller(replace(self.tenant, reason=REASON), Role.OPERATOR)

    def sets(self, side: str, kind: str, secret: tuple[str, str] | None, **values: str) -> None:
        """Chooses `kind` for the side at the web API's address, with its values and its secret, if given."""
        for name, value in {"sign_in": kind, "base_url": self.api.url, **values}.items():
            set_setting(self.store, self.operator(), Target(SHOP_API, f"{side}.{name}"), value, allow_http=True)
        if secret is not None:
            set_secret(self.store, self.operator(), Target(SHOP_API, f"{side}.{secret[0]}"), secret[1], key=KEY)

    def test(self) -> tuple[CheckLine, ...]:
        return run_connection_test(self.store, self.operator(), SHOP_API, self.code, KEY, allow_http=True).lines


@pytest.fixture
def api() -> Iterator[WebApi]:
    yield from serving()


@pytest.fixture
def shop(
    store: Store, tenant: Context, record_package: Callable[[str], HostedCode], tmp_path: Path, api: WebApi
) -> Shop:
    module = f"shop_{secrets.token_hex(4)}"
    install(tmp_path, module)
    return Shop(store, tenant, record_package(FLOWS % {"module": module}), api)


def warnings(lines: tuple[CheckLine, ...]) -> list[CheckLine]:
    return [line for line in lines if line.part == "warning"]


def test_each_side_signs_in_by_its_own_kind(shop: Shop, api: WebApi):
    shop.sets("read", "api_key", ("api-key", SHOP_KEY))
    shop.sets("write", "password", ("password", SHOP_PASSWORD), user="feather")

    lines = shop.test()

    assert (lines[:2], warnings(lines)) == ((READ_OK, WRITE_OK), [])
    assert [(call.get("x-api-key"), "authorization" in call) for call in api.calls][:2] == [
        (SHOP_KEY, False),
        (None, True),
    ]


def test_a_side_with_no_sign_in_is_checked(shop: Shop):
    shop.sets("read", "none", None)

    assert shop.test()[:2] == (READ_OK, CheckLine("side", "write", "not_configured"))


def test_a_side_part_set_is_its_failed_line(shop: Shop, api: WebApi):
    shop.sets("read", "api_key", None)

    said = "the API key of the read side of shop-api isn't set"
    assert (shop.test()[0], api.calls) == (CheckLine("side", "read", "failed", said), [])


def test_both_sides_with_one_key_are_warned_about(shop: Shop):
    shop.sets("read", "api_key", ("api-key", SHOP_KEY))
    shop.sets("write", "api_key", ("api-key", SHOP_KEY))

    assert warnings(shop.test()) == [SHARED_CREDENTIALS]


def test_both_sides_as_one_user_are_warned_about(shop: Shop):
    shop.sets("read", "password", ("password", SHOP_PASSWORD), user="feather")
    shop.sets("write", "password", ("password", "an0ther-p4ssw0rd"), user="feather")

    assert warnings(shop.test()) == [SHARED_CREDENTIALS]


def test_sides_with_their_own_keys_are_not_warned_about(shop: Shop):
    shop.sets("read", "api_key", ("api-key", SHOP_KEY))
    shop.sets("write", "api_key", ("api-key", "an0ther-k3y"))

    assert warnings(shop.test()) == []


def test_sides_with_no_sign_in_are_not_warned_about(shop: Shop):
    shop.sets("read", "none", None)
    shop.sets("write", "none", None)

    assert warnings(shop.test()) == []


def test_both_sides_with_one_client_id_are_warned_about(shop: Shop, token_address: TokenAddress):
    token_address.answers(body={"access_token": "acc3ss-t0k3n", "expires_in": 3600})
    client = {"token_url": token_address.url, "client_id": "feather"}
    shop.sets("read", "client_details", ("client-secret", CLIENT_SECRET), **client)
    shop.sets("write", "client_details", ("client-secret", CLIENT_SECRET), **client)

    assert warnings(shop.test()) == [SAME_CLIENT_ID]
