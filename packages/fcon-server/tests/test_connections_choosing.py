"""Saving how a side signs in, whole or not at all (spec: sign-in-choice; http-connector design decision 3).

One transaction keeps the kind, the address, the values and the reason, each value with its own
version and audit record; a refusal keeps nothing, is audited, and says what to give.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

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
    HttpSettings,
    shop_api,
)
from connections_kit import ERP, KEY_TEXT, operator, recorder, shop, viewer

from fcon_server.catalog.recording import record
from fcon_server.connections.changing import Changed, Target, set_setting
from fcon_server.connections.choosing import SideChoice, choose_sign_in
from fcon_server.connections.refusals import (
    ChangedSinceReadError,
    ConnectionRefusedError,
    NoSuchConnectionError,
    RefreshTokenInUseError,
    SecretTooShortError,
)
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.connections.shown_values import Source
from fcon_server.connections.viewing import show_connection
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import NotAllowedError

pytestmark = pytest.mark.database

KEY = EncryptionKey(KEY_TEXT)
BY_KEY = {"header": "X-Api-Key", "api-key": SHOP_KEY}
BY_PASSWORD = {"user": "feather", "password": SHOP_PASSWORD}
BY_CLIENT = {"token_url": TOKEN_ADDRESS, "client_id": "feather", "client-secret": CLIENT_SECRET, "client_auth": "body"}


@dataclass(frozen=True)
class Audited:
    table_name: str
    action: str
    reason: str | None
    name: str | None


_AUDIT = """
    SELECT table_name, action, reason, coalesce(after ->> 'setting', after ->> 'secret', before ->> 'secret', row_key) AS name
    FROM fcon.audit WHERE tenant_id = %(tenant_id)s
        AND table_name IN ('fcon.connection_setting', 'fcon.connection_secret') ORDER BY id
"""


@dataclass
class Shop:
    """The connection "shop-api", whose read side the tests choose a sign-in for as its page does."""

    store: Store
    tenant: Context

    def versions(self, side: str = "read") -> dict[str, int]:
        """What the page reads: the version of each value of the side."""
        shown = show_connection(self.store, operator(self.tenant), SHOP_API)
        every = {each.setting: each.version for each in shown.settings} | {
            each.secret: each.version for each in shown.secrets
        }
        return {name.removeprefix(f"{side}."): at for name, at in every.items() if name.startswith(f"{side}.")}

    def saves(
        self,
        option: str,
        values: Mapping[str, str],
        *,
        base_url: str = ADDRESS,
        reason: str | None = "first setup",
        side: str = "read",
        versions: Mapping[str, int] | None = None,
        allow_http: bool = False,
    ) -> Changed:
        read = self.versions(side) if versions is None else versions
        chosen = SideChoice(SHOP_API, side, option, base_url, values, read)
        return choose_sign_in(self.store, operator(self.tenant, reason), chosen, key=KEY, allow_http=allow_http)

    def refused(self, option: str, values: Mapping[str, str], **how: Any) -> str:
        """Why the Save is refused, after checking that it kept nothing."""
        before = self.holds()
        with pytest.raises(ConnectionRefusedError) as refused:
            self.saves(option, values, **how)
        assert self.holds() == before
        return str(refused.value)

    def holds(self) -> dict[str, str]:
        """Each operator's value of the connection, a secret's as "set", by name."""
        shown = show_connection(self.store, operator(self.tenant), SHOP_API)
        settings = {
            each.setting: each.value for each in shown.settings if each.source is Source.OPERATOR and each.value
        }
        return settings | {each.secret: "set" for each in shown.secrets if each.is_set}

    def audited(self) -> list[Audited]:
        with self.store.transaction(self.tenant) as tx:
            return tx.fetch_all(Audited, _AUDIT)


@pytest.fixture
def shop_(store: Store, tenant: Context) -> Shop:
    record(store, recorder(tenant), shop_api())
    return Shop(store, tenant)


# -- what one Save keeps ----------------------------------------------------------------------------


def test_a_save_keeps_the_kind_the_address_and_the_values(shop_: Shop):
    shop_.saves("api_key", {**BY_KEY, "header": "X-Key"})

    assert shop_.holds() == {
        "read.sign_in": "api_key",
        "read.base_url": ADDRESS,
        "read.header": "X-Key",
        "read.api-key": "set",
    }


def test_each_value_saved_is_audited_with_the_one_reason(shop_: Shop):
    shop_.saves("api_key", {**BY_KEY, "header": "X-Key"})

    names = ["read.base_url", "read.sign_in", "read.header", "read.api-key"]
    assert [(each.name, each.reason) for each in shop_.audited()] == [(name, "first setup") for name in names]


def test_a_save_gives_the_kinds_setting_and_its_version(shop_: Shop):
    shop_.saves("none", {})

    assert shop_.saves("api_key", BY_KEY) == Changed(SHOP_API, "read.sign_in", 2)


def test_a_save_that_changes_no_kind_gives_the_version_it_has(shop_: Shop):
    shop_.saves("api_key", BY_KEY)

    assert shop_.saves("api_key", {**BY_KEY, "header": "X-Key"}) == Changed(SHOP_API, "read.sign_in", 1)


def test_only_the_chosen_kinds_values_are_kept(shop_: Shop):
    shop_.saves("none", {**BY_KEY, **BY_PASSWORD})

    assert shop_.holds() == {"read.sign_in": "none", "read.base_url": ADDRESS}


def test_a_value_left_as_it_was_is_not_written_again(shop_: Shop):
    shop_.saves("api_key", BY_KEY)

    shop_.saves("api_key", {"header": "X-Key", "api-key": ""})

    assert shop_.versions()["base_url"] == 1


def test_an_oauth2_side_is_saved_with_how_its_client_details_are_sent(shop_: Shop):
    shop_.saves("client_details", {**BY_CLIENT, "scope": "orders"})

    held = shop_.holds()
    assert (held["read.client_auth"], held["read.scope"], held["read.client-secret"]) == ("body", "orders", "set")


def test_the_values_a_save_leaves_as_the_code_gives_them_are_kept_too(shop_: Shop):
    """A later version's other default changes nothing of a choice an operator saved."""
    shop_.saves("client_details", {"token_url": TOKEN_ADDRESS, "client_id": "feather", "client-secret": CLIENT_SECRET})

    assert shop_.holds()["read.client_auth"] == "basic"


def test_the_kind_is_kept_though_the_code_gives_it(store: Store, tenant: Context):
    class OpenByDefault(HttpSettings):
        """A side whose code gives it no sign-in until an operator chooses."""

        sign_in: Literal["none", "api_key", "password", "client_details", "refresh_token"] = "none"

    record(store, recorder(tenant), shop_api(OpenByDefault))
    shop = Shop(store, tenant)

    shop.saves("none", {})

    assert shop.holds()["read.sign_in"] == "none"


def test_an_optional_value_left_empty_is_cleared(shop_: Shop):
    shop_.saves("client_details", {**BY_CLIENT, "scope": "orders"})

    shop_.saves("client_details", {**BY_CLIENT, "client-secret": "", "scope": ""})

    assert "read.scope" not in shop_.holds()


# -- a secret left empty ------------------------------------------------------------------------------


def test_a_secret_left_empty_keeps_the_one_kept(shop_: Shop):
    shop_.saves("api_key", BY_KEY)

    shop_.saves("api_key", {"header": "X-Key", "api-key": ""})

    assert (shop_.holds()["read.api-key"], shop_.versions()["api-key"]) == ("set", 1)


def test_a_new_address_without_the_key_is_refused(shop_: Shop):
    shop_.saves("api_key", BY_KEY)

    said = shop_.refused("api_key", {"header": "X-Api-Key", "api-key": ""}, base_url=OTHER_ADDRESS)

    assert said == "a new address needs the API key again"


def test_a_new_token_address_names_each_secret_it_needs_again(shop_: Shop):
    values = {**BY_CLIENT, "refresh-token": REFRESH_TOKEN}
    shop_.saves("refresh_token", values)

    moved = {**values, "token_url": "https://eu.login.example/token", "client-secret": "", "refresh-token": ""}

    assert shop_.refused("refresh_token", moved) == "a new address needs the client secret and refresh token again"


def test_a_new_address_with_the_key_typed_again_is_saved(shop_: Shop):
    shop_.saves("api_key", BY_KEY)

    shop_.saves("api_key", BY_KEY, base_url=OTHER_ADDRESS)

    assert (shop_.holds()["read.base_url"], shop_.holds()["read.api-key"]) == (OTHER_ADDRESS, "set")


def test_a_new_key_alone_changes_only_the_key(shop_: Shop):
    shop_.saves("api_key", BY_KEY)
    before = shop_.versions()

    shop_.saves("api_key", {**BY_KEY, "api-key": "another-k3y"})

    assert shop_.versions() == before | {"api-key": 2}


def test_another_kind_removes_the_old_kinds_secret(shop_: Shop):
    shop_.saves("api_key", BY_KEY)

    shop_.saves("password", BY_PASSWORD, reason="the shop's new sign-in")

    removed = Audited("fcon.connection_secret", "delete", "another kind of sign-in was chosen", "read.api-key")
    assert ("read.api-key" in shop_.holds(), removed in shop_.audited()) == (False, True)


def test_another_kind_needs_its_own_secret_though_the_old_one_had_one_of_that_name(shop_: Shop):
    shop_.saves("client_details", BY_CLIENT)

    said = shop_.refused("refresh_token", {**BY_CLIENT, "client-secret": "", "refresh-token": REFRESH_TOKEN})

    assert said == "give the client secret"


# -- a refused Save keeps nothing ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("option", "values", "said"),
    [
        ("", {}, "choose how this side signs in"),
        ("api_key", {"header": "X-Api-Key", "api-key": ""}, "give the API key"),
        ("password", {}, "give the user, the password"),
        (
            "client_details",
            {},
            "give the token address, the client id, the client secret",
        ),
        ("password", {"user": "fea:ther", "password": SHOP_PASSWORD}, "the user can't have a colon or a line break"),
    ],
)
def test_a_choice_that_lacks_a_value_is_refused_saying_what_to_give(
    shop_: Shop, option: str, values: dict[str, str], said: str
):
    assert shop_.refused(option, values, reason=None) == said


def test_a_header_left_empty_takes_the_usual_one(shop_: Shop):
    shop_.saves("api_key", {"header": "", "api-key": SHOP_KEY})

    assert shop_.holds()["read.header"] == "X-Api-Key"


def test_a_value_the_kind_could_not_use_is_replaced_by_the_one_typed(shop_: Shop):
    """The kind is written before its values: the side half written is not what is judged."""
    set_setting(shop_.store, operator(shop_.tenant), Target(SHOP_API, "read.user"), "fea:ther")

    shop_.saves("password", BY_PASSWORD)

    assert (shop_.holds()["read.sign_in"], shop_.holds()["read.user"]) == ("password", "feather")


@pytest.mark.parametrize(
    ("base_url", "said"),
    [
        ("", "give the address of the API, such as https://api.shop.example/v2"),
        ("http://api.shop.example/v2", "the address must start with https, because this side signs in there"),
    ],
)
def test_an_address_the_side_cannot_sign_in_at_is_refused(shop_: Shop, base_url: str, said: str):
    assert shop_.refused("api_key", BY_KEY, base_url=base_url) == said


def test_a_plain_http_address_is_saved_for_a_side_with_no_sign_in(shop_: Shop):
    shop_.saves("none", {}, base_url="http://api.shop.example/v2")

    assert shop_.holds()["read.base_url"] == "http://api.shop.example/v2"


def test_a_side_moves_from_a_plain_http_address_to_a_key_at_an_https_one(shop_: Shop):
    shop_.saves("none", {}, base_url="http://api.shop.example/v2")

    shop_.saves("api_key", BY_KEY)

    assert shop_.holds()["read.sign_in"] == "api_key"


def test_a_plain_http_address_is_saved_by_a_server_set_up_for_development(shop_: Shop):
    shop_.saves("api_key", BY_KEY, base_url="http://127.0.0.1:8000", allow_http=True)

    assert shop_.holds()["read.base_url"] == "http://127.0.0.1:8000"


def test_a_choice_without_a_reason_is_refused(shop_: Shop):
    assert shop_.refused("none", {}, reason=" ") == "every change to a connection needs a reason"


def test_a_reason_too_long_is_refused(shop_: Shop):
    assert "at most" in shop_.refused("none", {}, reason="x" * 501)


def test_a_value_the_connection_refuses_half_way_rolls_all_back(shop_: Shop):
    with_short_secret = {**BY_KEY, "header": "X-Key", "api-key": "k"}

    with pytest.raises(SecretTooShortError):
        shop_.saves("api_key", with_short_secret)

    assert shop_.holds() == {}


def test_a_refresh_token_of_the_other_side_is_refused_keeping_nothing(shop_: Shop):
    values = {**BY_CLIENT, "refresh-token": REFRESH_TOKEN}
    shop_.saves("refresh_token", values)

    with pytest.raises(RefreshTokenInUseError):
        shop_.saves("refresh_token", values, side="write")

    assert [name for name in shop_.holds() if name.startswith("write.")] == []


def test_a_refused_choice_is_audited_without_a_value_of_a_secret(shop_: Shop):
    shop_.refused("api_key", BY_KEY, base_url="http://api.shop.example/v2")

    assert shop_.audited() == [
        Audited(
            "fcon.connection_setting",
            "refused",
            "the address must start with https, because this side signs in there.",
            "shop-api/read.sign_in",
        )
    ]


@pytest.mark.parametrize("name", ["read.base_url", "read.user"])
def test_a_value_changed_since_the_page_read_it_is_refused(shop_: Shop, name: str):
    read = shop_.versions()
    set_setting(shop_.store, operator(shop_.tenant), Target(SHOP_API, name), ADDRESS)

    with pytest.raises(ChangedSinceReadError):
        shop_.saves("api_key", BY_KEY, versions=read)


# -- who and what -----------------------------------------------------------------------------------------


def a_choice(connection: str) -> SideChoice:
    return SideChoice(connection, "read", "none", ADDRESS, {}, {})


def test_a_viewer_may_not_choose(store: Store, shop_: Shop):
    with pytest.raises(NotAllowedError):
        choose_sign_in(store, viewer(shop_.tenant), a_choice(SHOP_API), key=KEY, allow_http=False)


def test_an_unknown_connection_is_refused(store: Store, shop_: Shop):
    with pytest.raises(NoSuchConnectionError):
        choose_sign_in(store, operator(shop_.tenant), a_choice("nowhere"), key=KEY, allow_http=False)


def test_a_connection_that_offers_no_choice_is_refused(store: Store, tenant: Context):
    record(store, recorder(tenant), shop())

    with pytest.raises(ConnectionRefusedError, match="erp-prices offers no choice"):
        choose_sign_in(store, operator(tenant), a_choice(ERP), key=KEY, allow_http=False)
