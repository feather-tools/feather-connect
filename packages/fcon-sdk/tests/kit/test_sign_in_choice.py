"""Declaring that a connection's operator chooses how each side signs in (spec: sign-in-choice; http-connector design decision 1).

`SignInChoice` maps each option of the connection's kind setting to a way of signing in, whose
parts name the connection's fields; `ConnectorPackage` refuses one that does not fit its
connection. `in_force` gives the way a side's settings choose, and the catalog's spelling of the
choice reads back as it was declared.
"""

from collections.abc import Callable
from typing import Any, Literal

import pytest

import fcon_sdk as fc
from fcon_sdk.kit import ApiKey, ConnectorPackage, NoSignIn, OAuth2, SignInChoice, UserPassword
from fcon_sdk.kit.sign_in_choice import is_basic_user, is_header_name, sign_in_from_json

SHOP = "fcon-connector-shop"


class ShopConnection(fc.Settings):
    """What an operator sets for a side of the shop: how it signs in, its address, and each way's values."""

    sign_in: Literal["none", "api_key", "password", "client_details", "refresh_token"]
    base_url: str
    header: str = "X-Api-Key"
    api_key: fc.Secret = fc.Secret("api-key")
    user: str | None = None
    password: fc.Secret = fc.Secret("password")
    token_url: str | None = None
    client_id: str | None = None
    client_secret: fc.Secret = fc.Secret("client-secret")
    refresh_token: fc.Secret = fc.Secret("refresh-token")
    scope: str | None = None
    client_auth: Literal["basic", "body"] = "basic"
    page_size: int = 100
    region: Literal["eu", "in"] = "eu"
    size: Literal[1, 2] = 1


def by_token(**given: Any) -> OAuth2:
    declared: dict[str, Any] = {
        "grant": "client_credentials",
        "token_url": "token_url",
        "client_id": "client_id",
        "client_secret": "client_secret",
        "scope": "scope",
        "base_url": "base_url",
        "client_auth_from": "client_auth",
    }
    return OAuth2(**(declared | given))


KINDS = {
    "none": NoSignIn(),
    "api_key": ApiKey(),
    "password": UserPassword(),
    "client_details": by_token(),
    "refresh_token": by_token(grant="refresh_token", refresh_token="refresh_token"),
}


def choice(**kinds: Any) -> SignInChoice:
    return SignInChoice(kinds=KINDS | kinds)


def shop_package(sign_in: object, connection: type[fc.Settings] = ShopConnection) -> ConnectorPackage:
    return ConnectorPackage(SHOP, system="Shop", connection=connection, sign_in=sign_in)  # pyright: ignore[reportArgumentType] - what the test gives


def refusal(make: Callable[[], object]) -> fc.FlowCodeError:
    with pytest.raises(fc.FlowCodeError) as refused:
        make()
    return refused.value


def test_a_package_offers_a_choice_of_sign_in():
    offered = choice()

    assert shop_package(offered).sign_in is offered


@pytest.mark.parametrize(
    ("given", "code"),
    [
        ({"kinds": {}}, "sign-in-choice-without-kinds"),
        ({"kinds": None}, "sign-in-choice-without-kinds"),
        ({"kinds": {"api_key": "api_key"}}, "bad-sign-in-kind"),
        ({"kinds": {"client_details": by_token(base_url="shop_url")}}, "sign-in-base-address-differs"),
        ({"kinds": {"a_key": ApiKey(), "another_key": ApiKey(key="password")}}, "sign-in-kinds-alike"),
        ({"kinds": {"in_a_header": by_token(), "in_the_form": by_token(client_auth="body")}}, "sign-in-kinds-alike"),
        ({"kinds": {"client_details": by_token(write_uses_read_client=True)}}, "write-read-client-in-choice"),
    ],
    ids=[
        "none",
        "not-a-mapping",
        "not-a-way",
        "another-base-address",
        "two-keys",
        "two-of-one-grant",
        "write-side-on-the-read-client",
    ],
)
def test_a_choice_the_hub_cannot_offer_is_refused(given: dict[str, Any], code: str):
    assert refusal(lambda: SignInChoice(**given)).code == code


def test_two_kinds_a_page_would_show_alike_are_refused_naming_both():
    made = refusal(lambda: choice(another_key=ApiKey(key="password")))

    assert (
        made.message
        == "the options 'api_key' and 'another_key' both offer ApiKey, so an operator can't tell them apart"
    )


@pytest.mark.parametrize(
    ("offered", "code"),
    [
        (choice(api_key=ApiKey(key="header")), "sign-in-secret-not-secret"),
        (choice(password=UserPassword(password="user")), "sign-in-secret-not-secret"),
        (choice(api_key=ApiKey(key="the_key")), "sign-in-field-unknown"),
        (choice(api_key=ApiKey(header="page_size")), "sign-in-field-not-text"),
        (choice(password=UserPassword(user="password")), "sign-in-field-not-text"),
        (choice(client_details=by_token(client_id="page_size")), "sign-in-field-not-text"),
        (SignInChoice(base_url="shop_url", kinds={"none": NoSignIn()}), "sign-in-field-unknown"),
        (SignInChoice(kind="how", kinds=KINDS), "sign-in-field-unknown"),
        (SignInChoice(kind="header", kinds=KINDS), "sign-in-kinds-differ"),
        (SignInChoice(kinds={"none": NoSignIn()}), "sign-in-kinds-differ"),
        (choice(client_details=by_token(client_auth_from="region")), "bad-client-auth"),
        (choice(client_details=by_token(client_auth_from="size")), "bad-client-auth"),
        (choice(client_details=by_token(client_auth_from="how")), "sign-in-field-unknown"),
    ],
    ids=[
        "plain-key",
        "plain-password",
        "unknown-key",
        "header",
        "user",
        "oauth2-part",
        "base-address",
        "unknown-kind-setting",
        "kind-not-a-choice",
        "an-option-with-no-way",
        "client-auth-options",
        "client-auth-numbers",
        "client-auth-unknown",
    ],
)
def test_a_choice_that_does_not_fit_its_connection_is_refused(offered: SignInChoice, code: str):
    assert refusal(lambda: shop_package(offered)).code == code


def test_a_key_kept_as_a_plain_setting_is_refused_saying_it_must_be_a_secret():
    made = refusal(lambda: shop_package(choice(api_key=ApiKey(key="header"))))

    assert made.message == "the API key of the sign-in must be a secret, and header is a plain setting"


@pytest.mark.parametrize(
    ("reserved", "code"),
    [("access_token", "access-token-reserved"), ("sign_in_secret", "sign-in-secret-reserved")],
)
def test_a_connection_declaring_a_secret_the_hub_gives_is_refused(reserved: str, code: str):
    class Reserving(ShopConnection):
        """A shop side with a secret named as one the hub gives."""

        mine: fc.Secret = fc.Secret(reserved)

    assert refusal(lambda: shop_package(choice(), Reserving)).code == code


def test_an_oauth2_sign_in_outside_a_choice_takes_no_client_auth_from_a_setting():
    assert refusal(lambda: shop_package(by_token())).code == "client-auth-outside-choice"


@pytest.mark.parametrize("option", ["none", "api_key", "password"])
def test_the_way_in_force_is_the_one_the_side_chose(option: str):
    assert choice().in_force({"sign_in": option}) == KINDS[option]


@pytest.mark.parametrize("settings", [{}, {"sign_in": None}, {"sign_in": "gone"}], ids=["unset", "none", "no-longer"])
def test_no_way_is_in_force_until_one_offered_is_chosen(settings: dict[str, object]):
    assert choice().in_force(settings) is None


@pytest.mark.parametrize(("settings", "sent"), [({}, "basic"), ({"client_auth": "body"}, "body")], ids=["unset", "set"])
def test_the_oauth2_in_force_sends_the_client_as_the_setting_says(settings: dict[str, object], sent: str):
    in_force = choice().in_force({"sign_in": "client_details"} | settings)

    assert in_force == by_token(client_auth=sent, client_auth_from=None)


def test_an_oauth2_whose_client_auth_is_fixed_is_in_force_as_declared():
    fixed = by_token(client_auth="body", client_auth_from=None)

    assert choice(client_details=fixed).in_force({"sign_in": "client_details", "client_auth": "basic"}) == fixed


@pytest.mark.parametrize(
    ("option", "needed"),
    [
        ("none", {"base_url": "address"}),
        ("api_key", {"base_url": "address", "header": "header", "api_key": "API key"}),
        ("password", {"base_url": "address", "user": "user", "password": "password"}),
        (
            "refresh_token",
            {
                "base_url": "address",
                "token_url": "token address",
                "client_id": "client id",
                "client_secret": "client secret",
                "refresh_token": "refresh token",
            },
        ),
    ],
)
def test_a_way_says_the_fields_it_cannot_do_without(option: str, needed: dict[str, str]):
    assert list(choice().needed(option).items()) == list(needed.items())


def test_every_field_the_choice_names_is_marked_in_the_connections_schema():
    properties = shop_package(choice()).connection_schema()["properties"]

    assert [name for name, schema in properties.items() if not schema.get("x-fcon-sign-in")] == [
        "page_size",
        "region",
        "size",
    ]


def test_the_package_is_given_only_the_base_address_of_the_fields_the_choice_names():
    offered = choice()

    assert offered.named_fields() - offered.worker_only() == {"base_url"}


def test_a_choice_read_back_from_the_catalog_is_the_one_declared():
    assert sign_in_from_json(choice().as_json(), "shop-flows.orders") == choice()


def test_an_oauth2_sign_in_read_back_from_the_catalog_is_the_one_declared():
    plain = by_token(client_auth_from=None)

    assert sign_in_from_json(plain.as_json(), "shop-flows.orders") == plain


def test_a_choice_is_kept_as_the_names_of_its_fields():
    offered = SignInChoice(kinds={"none": NoSignIn(), "api_key": ApiKey(), "password": UserPassword()})

    assert offered.as_json() == {
        "kind": "sign_in",
        "base_url": "base_url",
        "kinds": {
            "none": {"way": "none"},
            "api_key": {"way": "api_key", "header": "header", "key": "api_key"},
            "password": {"way": "password", "user": "user", "password": "password"},
        },
    }


def spelled(**given: object) -> dict[str, object]:
    return {"kind": "sign_in", "base_url": "base_url", "kinds": {"none": {"way": "none"}}} | given


@pytest.mark.parametrize(
    "wrong",
    [
        ["none"],
        spelled(more="x"),
        spelled(kind=7),
        spelled(base_url=None),
        spelled(kinds=["none"]),
        spelled(kinds={"none": "none"}),
        spelled(kinds={"none": {}}),
        spelled(kinds={"none": {"way": "magic"}}),
        spelled(kinds={"none": {"way": ["none"]}}),
        spelled(kinds={"none": {"way": "none", "header": "header"}}),
        spelled(kinds={"api_key": {"way": "api_key", "header": "header", "key": 7}}),
        spelled(kinds={"client_details": {"way": "oauth2"}}),
        spelled(kinds={"client_details": {"way": "oauth2", **by_token().as_json(), "client_auth_from": 7}}),
    ],
    ids=[
        "not-an-object",
        "a-key-unknown",
        "kind-not-text",
        "no-base-address",
        "kinds-not-an-object",
        "a-way-not-an-object",
        "no-way",
        "an-unknown-way",
        "a-way-not-text",
        "a-part-unknown",
        "a-name-not-text",
        "oauth2-parts-missing",
        "client-auth-not-text",
    ],
)
def test_a_choice_spelled_wrong_in_the_catalog_is_refused(wrong: object):
    made = refusal(lambda: sign_in_from_json(wrong, "shop-flows.orders"))

    assert (made.code, made.where) == ("bad-sign-in", "shop-flows.orders")


@pytest.mark.parametrize(
    ("name", "is_one"),
    [
        ("X-Api-Key", True),
        ("Authorization", True),
        ("", False),
        ("X Key", False),
        ("X-Key\r\nX-Admin", False),
        ("X-Key\n", False),
        ("Schlüssel", False),
        ("Host", False),
        ("content-length", False),
    ],
)
def test_a_header_name_is_one_an_api_key_can_go_in(name: str, is_one: bool):
    assert is_header_name(name) is is_one


@pytest.mark.parametrize(
    ("user", "is_one"), [("shop", True), ("José", True), ("", False), ("shop:x", False), ("shop\r\nx", False)]
)
def test_a_user_is_one_a_basic_sign_in_can_send(user: str, is_one: bool):
    assert is_basic_user(user) is is_one
