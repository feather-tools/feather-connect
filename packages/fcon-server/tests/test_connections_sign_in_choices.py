"""The rules of a side whose operator chooses its sign-in: the kind in force, what it lacks, what is wrong (ADR 0057)."""

import pytest
from choice_kit import (
    ADDRESS,
    CHOICE,
    SHOP_API,
    SHOP_KEY,
    TOKEN_ADDRESS,
    PagedSettings,
    connector,
    shop_api,
)
from connections_kit import KEY_TEXT, operator, recorder

from fcon_server.catalog.recording import record
from fcon_server.connections.changing import Target, clear_setting, set_secret, set_setting
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.connections.sign_in_choices import (
    BAD_HEADER,
    BAD_USER,
    GIVE_THE_ADDRESS,
    ChoiceSide,
    ChoiceValues,
    Unmet,
    addresses_for,
    choice_side,
    missing,
    option_of,
    problem_with,
    read_choice,
    unmet,
    unmet_words,
)
from fcon_server.connections.sign_in_values import addresses_fingerprint, side_sign_in
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

HTTPS = "the address must start with https, because this side signs in there"


def reading_side() -> ChoiceSide:
    side = choice_side(connector("read"))
    assert side is not None
    return side


# -- which side offers a choice ------------------------------------------------------------------


def test_a_connector_whose_package_offers_a_choice_is_a_choices_side():
    side = reading_side()

    assert (side.connection, side.side, side.choice) == (SHOP_API, "read", CHOICE)


@pytest.mark.parametrize(
    "without", [{"sign_in": None}, {"side": None}, {"connection": None}], ids=["sign-in", "side", "connection"]
)
def test_a_connector_without_a_choice_a_side_or_a_connection_is_none(without: dict[str, None]):
    assert choice_side(connector("read") | without) is None


def test_a_fixed_oauth2_sign_in_is_no_choice():
    assert choice_side(connector("read") | {"sign_in": {"grant": "client_credentials"}}) is None


def test_a_choice_is_no_fixed_oauth2_sign_in():
    assert side_sign_in(connector("read")) is None


# -- what is stored ------------------------------------------------------------------------------


@pytest.fixture
def shop(store: Store, tenant: Context) -> Context:
    record(store, recorder(tenant), shop_api(PagedSettings))
    return tenant


def held(store: Store, context: Context) -> ChoiceValues:
    side = choice_side(connector("read", PagedSettings))
    assert side is not None
    with store.transaction(context) as tx:
        return read_choice(tx, side)


@pytest.mark.database
def test_a_side_never_set_has_no_values(store: Store, shop: Context):
    values = held(store, shop)

    assert (values.has_values, values.settings["header"], values.settings["sign_in"]) == (False, "X-Api-Key", None)


@pytest.mark.database
def test_a_side_with_only_a_setting_of_the_connections_own_has_values(store: Store, shop: Context):
    set_setting(store, operator(shop), Target(SHOP_API, "read.page_size"), "50")

    assert held(store, shop).has_values


@pytest.mark.database
def test_a_side_whose_only_setting_was_cleared_has_no_values(store: Store, shop: Context):
    set_setting(store, operator(shop), Target(SHOP_API, "read.user"), "feather")
    clear_setting(store, operator(shop), Target(SHOP_API, "read.user"))

    values = held(store, shop)

    assert (values.has_values, values.versions["read.user"]) == (False, 2)


@pytest.mark.database
def test_a_side_is_never_given_the_other_sides_values(store: Store, shop: Context):
    set_secret(store, operator(shop), Target(SHOP_API, "write.api-key"), SHOP_KEY, key=EncryptionKey(KEY_TEXT))

    assert held(store, shop).secrets == {}


# -- the kind in force -----------------------------------------------------------------------------


@pytest.mark.parametrize(("chosen", "in_force"), [("api_key", "api_key"), (None, None), ("a_kind_gone", None)])
def test_the_kind_in_force_is_one_the_package_offers(chosen: str | None, in_force: str | None):
    assert option_of(CHOICE, {"sign_in": chosen}) == in_force


@pytest.mark.parametrize(
    ("option", "lacks"),
    [
        ("none", ["address"]),
        ("api_key", ["address", "header", "API key"]),
        ("password", ["address", "user", "password"]),
        ("client_details", ["address", "token address", "client id", "client secret"]),
        ("refresh_token", ["address", "token address", "client id", "client secret", "refresh token"]),
    ],
)
def test_a_kind_lacks_only_what_it_needs(option: str, lacks: list[str]):
    assert missing(CHOICE, option, lambda _name: False) == lacks


# -- whether a side is ready ---------------------------------------------------------------------------

BY_KEY = {"sign_in": "api_key", "base_url": ADDRESS, "header": "X-Api-Key"}
FOR_ADDRESS = addresses_fingerprint("", ADDRESS)


@pytest.mark.parametrize(
    ("settings", "saved_for", "found"),
    [
        (BY_KEY, {"api_key": FOR_ADDRESS}, ()),
        ({}, {}, (Unmet("sign_in", "kind of sign-in"),)),
        ({"sign_in": "a_kind_gone"}, {}, (Unmet("sign_in", "kind of sign-in"),)),
        (BY_KEY, {}, (Unmet("api_key", "API key"),)),
        (BY_KEY | {"header": ""}, {"api_key": FOR_ADDRESS}, (Unmet("header", "header"),)),
        (BY_KEY, {"api_key": "another"}, (Unmet("api_key", "API key", is_for_another_address=True),)),
        (BY_KEY, {"api_key": None}, (Unmet("api_key", "API key", is_for_another_address=True),)),
    ],
    ids=["ready", "nothing-chosen", "kind-gone", "no-key", "no-header", "another-address", "address-unknown"],
)
def test_a_side_is_ready_once_it_holds_what_its_kind_needs(
    settings: dict[str, str | None], saved_for: dict[str, str | None], found: tuple[Unmet, ...]
):
    assert unmet(reading_side(), settings, saved_for) == found


@pytest.mark.parametrize(
    ("found", "said"),
    [
        ([Unmet("api_key", "API key")], "the API key isn't set"),
        ([Unmet("user", "user"), Unmet("password", "password")], "the user and password aren't set"),
        (
            [Unmet("base_url", "address"), Unmet("api_key", "API key", is_for_another_address=True)],
            "the address isn't set",
        ),
        (
            [Unmet("api_key", "API key", is_for_another_address=True)],
            "the API key must be set again: its address changed",
        ),
    ],
)
def test_why_a_side_is_not_ready_is_said_what_is_not_set_first(found: list[Unmet], said: str):
    assert unmet_words(found) == said


# -- where a secret goes -----------------------------------------------------------------------------


def test_a_key_goes_to_the_sides_address_alone():
    settings = {"sign_in": "api_key", "base_url": ADDRESS, "token_url": TOKEN_ADDRESS}

    assert addresses_for(reading_side(), settings, "api_key") == addresses_fingerprint("", ADDRESS)


def test_a_client_secret_goes_to_the_token_address_too_whatever_kind_is_in_force():
    settings = {"sign_in": "api_key", "base_url": ADDRESS, "token_url": TOKEN_ADDRESS}

    assert addresses_for(reading_side(), settings, "client_secret") == addresses_fingerprint(TOKEN_ADDRESS, ADDRESS)


def test_a_secret_set_before_any_address_goes_to_none():
    assert addresses_for(reading_side(), {}, "client_secret") == addresses_fingerprint("", "")


# -- what can't be signed in with ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("settings", "said"),
    [
        ({"sign_in": "api_key", "base_url": "http://api.shop.example"}, HTTPS),
        ({"sign_in": "none", "base_url": "http://api.shop.example"}, None),
        ({"base_url": "http://api.shop.example"}, None),
        ({"sign_in": "api_key"}, None),
        ({"sign_in": "none", "base_url": "api.shop.example"}, GIVE_THE_ADDRESS),
        ({"sign_in": "none", "base_url": "ftp://api.shop.example"}, GIVE_THE_ADDRESS),
        ({"sign_in": "none", "base_url": "https://[oops"}, GIVE_THE_ADDRESS),
        ({"sign_in": "none", "base_url": "https://api.shop.example/a b"}, GIVE_THE_ADDRESS),
        ({"sign_in": "none", "base_url": "https://api.shop.example/\r\nx"}, GIVE_THE_ADDRESS),
        ({"sign_in": "none", "base_url": "https://api.shop.example:port"}, GIVE_THE_ADDRESS),
        ({"sign_in": "none", "base_url": "https://api.shop.example/v2?k=1"}, GIVE_THE_ADDRESS),
        ({"sign_in": "none", "base_url": "https://api.shop.example/v2#top"}, GIVE_THE_ADDRESS),
        ({"sign_in": "api_key", "base_url": "HTTPS://api.shop.example"}, None),
        (
            {"sign_in": "client_details", "base_url": ADDRESS, "token_url": "http://login.shop.example"},
            "the token address must start with https, because this side signs in there",
        ),
        (
            {"sign_in": "client_details", "base_url": ADDRESS, "token_url": "login"},
            "give the token address, such as https://login.shop.example/token",
        ),
        ({"sign_in": "api_key", "header": "X Api Key"}, BAD_HEADER),
        ({"sign_in": "api_key", "header": "X-Api-Key\r\nHost"}, BAD_HEADER),
        ({"sign_in": "password", "user": "fea:ther"}, BAD_USER),
        ({"sign_in": "password", "user": "feather", "base_url": ADDRESS}, None),
    ],
)
def test_what_is_wrong_with_a_sides_settings_is_said(settings: dict[str, str | None], said: str | None):
    assert problem_with(CHOICE, settings, allow_http=False) == said


def test_the_development_setting_lets_a_side_sign_in_over_plain_http():
    settings = {"sign_in": "api_key", "base_url": "http://127.0.0.1:8000"}

    assert problem_with(CHOICE, settings, allow_http=True) is None
