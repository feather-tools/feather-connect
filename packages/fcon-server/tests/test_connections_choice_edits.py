"""An operator's edit, one value at a time, of a side whose sign-in the operator chooses (spec: sign-in-choice).

http-connector design decision 3: an address change clears the secrets, another kind removes the
old kind's, each audited with why; a refresh token is one side's only; a plain http address is
refused for a side that signs in, unless the server is set up for development.
"""

from typing import Any

import psycopg
import pytest
from choice_kit import (
    ADDRESS,
    CLIENT_SECRET,
    OTHER_ADDRESS,
    REFRESH_TOKEN,
    SHOP_API,
    SHOP_KEY,
    SHOP_PASSWORD,
    TOKEN_ADDRESS,
    shop_api,
)
from connections_kit import KEY_TEXT, operator, recorder
from psycopg.rows import dict_row

from fcon_server.catalog.recording import record
from fcon_server.connections.changing import Target, clear_setting, set_secret, set_setting
from fcon_server.connections.refusals import CannotSignInError, RefreshTokenInUseError
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.connections.sign_in_values import addresses_fingerprint
from fcon_server.connections.tokens import REFRESH_HASH
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

KEY = EncryptionKey(KEY_TEXT)


class Shop:
    """The connection "shop-api" recorded in a tenant, edited as `fcon connections` does."""

    def __init__(self, store: Store, tenant: Context, url: str) -> None:
        self.store, self.tenant, self.url = store, tenant, url
        record(store, recorder(tenant), shop_api())

    def sets(self, name: str, value: str, *, allow_http: bool = False) -> None:
        set_setting(self.store, operator(self.tenant), Target(SHOP_API, name), value, allow_http=allow_http)

    def clears(self, name: str) -> None:
        clear_setting(self.store, operator(self.tenant), Target(SHOP_API, name))

    def seals(self, name: str, value: str) -> None:
        set_secret(self.store, operator(self.tenant), Target(SHOP_API, name), value, key=KEY)

    def signs_in_by_key(self) -> None:
        self.sets("read.sign_in", "api_key")
        self.sets("read.base_url", ADDRESS)
        self.seals("read.api-key", SHOP_KEY)

    def signs_in_by_client_details(self) -> None:
        self.sets("read.sign_in", "client_details")
        self.sets("read.base_url", ADDRESS)
        self.sets("read.token_url", TOKEN_ADDRESS)
        self.sets("read.client_id", "feather")
        self.seals("read.client-secret", CLIENT_SECRET)

    def rows(self, query: str) -> list[dict[str, Any]]:
        """The rows of the test's own query, its tenant given as %(t)s."""
        with psycopg.connect(self.url, autocommit=True) as connection:
            cursor = connection.cursor(row_factory=dict_row)
            cursor.execute(query, {"t": self.tenant.tenant_id})  # pyright: ignore[reportArgumentType, reportCallIssue] - the test's own SQL
            return cursor.fetchall() if cursor.description else []

    def secrets(self) -> dict[str, str]:
        """Each secret kept, with the addresses it was saved for."""
        rows = self.rows("SELECT secret, addresses_fingerprint FROM fcon.connection_secret WHERE tenant_id = %(t)s")
        return {row["secret"]: row["addresses_fingerprint"] for row in rows}

    def removed(self) -> list[tuple[str, str]]:
        """Each secret removed, by name, with the reason on its audit record."""
        rows = self.rows(
            "SELECT before ->> 'secret' AS secret, reason FROM fcon.audit WHERE tenant_id = %(t)s"
            " AND table_name = 'fcon.connection_secret' AND action = 'delete' ORDER BY id"
        )
        return [(row["secret"], row["reason"]) for row in rows]

    def token(self, side: str = "read") -> dict[str, Any]:
        """The side's token row."""
        [row] = self.rows(f"SELECT * FROM fcon.connection_token WHERE tenant_id = %(t)s AND side = '{side}'")  # noqa: S608  # the test's own
        return row

    def was_given_a_refresh_token(self) -> None:
        """The read side holds a refresh token the system gave."""
        self.rows(
            "UPDATE fcon.connection_token SET refresh_sealed = 'sealed', refresh_key_id = 'key',"
            " refresh_grant = 'client_credentials' WHERE tenant_id = %(t)s AND side = 'read'"
        )


@pytest.fixture
def shop(store: Store, tenant: Context, database_url: str) -> Shop:
    return Shop(store, tenant, database_url)


# -- the address ---------------------------------------------------------------------------------


def test_a_key_is_kept_with_the_address_it_was_saved_for(shop: Shop):
    shop.signs_in_by_key()

    assert shop.secrets() == {"read.api-key": addresses_fingerprint("", ADDRESS)}


def test_a_new_address_clears_the_key_audited_with_why(shop: Shop):
    shop.signs_in_by_key()

    shop.sets("read.base_url", OTHER_ADDRESS)

    assert (shop.secrets(), shop.removed()) == ({}, [("read.api-key", "the address changed")])


def test_the_address_cleared_clears_the_key(shop: Shop):
    shop.signs_in_by_key()

    shop.clears("read.base_url")

    assert shop.secrets() == {}


def test_the_same_address_set_again_keeps_the_key(shop: Shop):
    shop.signs_in_by_key()

    shop.sets("read.base_url", ADDRESS)

    assert set(shop.secrets()) == {"read.api-key"}


def test_a_new_token_address_clears_the_client_secret(shop: Shop):
    shop.signs_in_by_client_details()

    shop.sets("read.token_url", "https://login.other-shop.example/token")

    assert shop.secrets() == {}


def test_a_new_address_clears_the_refresh_token_the_system_gave(shop: Shop):
    shop.signs_in_by_client_details()
    shop.was_given_a_refresh_token()

    shop.sets("read.base_url", OTHER_ADDRESS)

    assert shop.token()["refresh_sealed"] is None


def test_a_new_header_keeps_the_key(shop: Shop):
    shop.signs_in_by_key()

    shop.sets("read.header", "X-Key")

    assert set(shop.secrets()) == {"read.api-key"}


def test_a_new_scope_keeps_the_refresh_token_the_system_gave(shop: Shop):
    shop.signs_in_by_client_details()
    shop.was_given_a_refresh_token()

    shop.sets("read.scope", "orders")

    assert shop.token()["refresh_key_id"] == "key"


# -- the kind ---------------------------------------------------------------------------------------


def test_another_kind_removes_the_old_kinds_secret_audited_with_why(shop: Shop):
    shop.signs_in_by_key()

    shop.sets("read.sign_in", "password")

    assert (shop.secrets(), shop.removed()) == ({}, [("read.api-key", "another kind of sign-in was chosen")])


def test_the_same_kind_set_again_keeps_its_secret(shop: Shop):
    shop.signs_in_by_key()

    shop.sets("read.sign_in", "api_key")

    assert set(shop.secrets()) == {"read.api-key"}


def test_a_secret_set_before_its_kind_is_kept_once_the_kind_is_chosen(shop: Shop):
    shop.sets("read.base_url", ADDRESS)
    shop.seals("read.api-key", SHOP_KEY)

    shop.sets("read.sign_in", "api_key")

    assert set(shop.secrets()) == {"read.api-key"}


def test_the_client_secret_goes_with_its_kind_though_the_new_one_has_one_too(shop: Shop):
    shop.signs_in_by_client_details()

    shop.sets("read.sign_in", "refresh_token")

    assert shop.secrets() == {}


def test_another_kind_clears_the_refresh_token_the_system_gave(shop: Shop):
    shop.signs_in_by_client_details()
    shop.was_given_a_refresh_token()

    shop.sets("read.sign_in", "none")

    assert shop.token()["refresh_sealed"] is None


def test_a_refresh_token_set_before_its_kind_stays_the_sides_own(shop: Shop):
    shop.signs_in_by_client_details()
    shop.seals("read.refresh-token", REFRESH_TOKEN)

    shop.sets("read.sign_in", "refresh_token")

    kept = shop.token()["refresh_hash"]
    assert (set(shop.secrets()), kept) == ({"read.refresh-token"}, KEY.keyed_hash(REFRESH_TOKEN, REFRESH_HASH))


def test_a_refresh_token_another_side_holds_is_refused(shop: Shop):
    shop.seals("read.refresh-token", REFRESH_TOKEN)

    with pytest.raises(RefreshTokenInUseError, match="read side of shop-api"):
        shop.seals("write.refresh-token", REFRESH_TOKEN)


def test_an_edit_of_one_side_leaves_the_others_secrets(shop: Shop):
    shop.signs_in_by_key()
    shop.seals("write.password", SHOP_PASSWORD)

    shop.sets("read.sign_in", "none")

    assert set(shop.secrets()) == {"write.password"}


def test_an_edit_moves_the_side_to_a_new_generation(shop: Shop):
    shop.signs_in_by_client_details()
    before = shop.token()["generation"]

    shop.sets("read.client_auth", "body")

    assert shop.token()["generation"] == before + 1


def test_a_name_with_no_side_is_no_sides_edit(shop: Shop):
    with pytest.raises(Exception, match="shop-api has no setting else.header"):
        shop.clears("else.header")


# -- what a side can't sign in with -------------------------------------------------------------------


def test_a_plain_http_address_is_refused_for_a_side_that_signs_in(shop: Shop):
    shop.sets("read.sign_in", "api_key")

    with pytest.raises(CannotSignInError, match="the address must start with https"):
        shop.sets("read.base_url", "http://api.shop.example/v2")


def test_a_kind_that_signs_in_is_refused_at_a_plain_http_address(shop: Shop):
    shop.sets("read.sign_in", "none")
    shop.sets("read.base_url", "http://api.shop.example/v2")

    with pytest.raises(CannotSignInError, match="the address must start with https"):
        shop.sets("read.sign_in", "api_key")


def test_a_plain_http_address_is_taken_by_a_server_set_up_for_development(shop: Shop):
    shop.sets("read.sign_in", "api_key")

    shop.sets("read.base_url", "http://127.0.0.1:8000", allow_http=True)

    assert shop.token()["generation"] > 0


def test_a_header_that_cannot_carry_a_key_is_refused_and_audited(shop: Shop):
    shop.sets("read.sign_in", "api_key")

    with pytest.raises(CannotSignInError):
        shop.sets("read.header", "X-Key: a\r\nHost")

    [refused] = shop.rows("SELECT row_key FROM fcon.audit WHERE tenant_id = %(t)s AND action = 'refused'")
    assert refused["row_key"] == "shop-api/read.header"
