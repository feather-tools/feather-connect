"""Declaring that a connector package's connection signs in with OAuth2 (spec: oauth2-sign-in; oauth2-tokens design decision 1).

`OAuth2` names the connection's fields that hold each part of the sign-in; `ConnectorPackage`
refuses one that names a field its connection doesn't have, a client secret or refresh token
that isn't a secret, a refresh-token grant without a refresh token, and a connection that
declares the access token the hub gives.
"""

from collections.abc import Callable
from typing import Any

import pytest

import fcon_sdk as fc
from fcon_sdk.kit import ConnectorPackage, OAuth2
from fcon_sdk.kit.sign_in import ConnectionField, fields_of_schema

POS = "fcon-connector-pos"


class PosConnection(fc.Settings):
    """What an operator sets for a side of a POS: its addresses, its client details, its refresh token."""

    base_url: str = "https://pos.example.test/api"
    token_url: str = "https://pos.example.test/oauth/token"
    client_id: str = "shop-client"
    client_secret: fc.Secret = fc.Secret("client-secret")
    refresh_token: fc.Secret = fc.Secret("refresh-token")
    scope: str | None = None
    page_size: int = 100


def by_refresh_token(**given: Any) -> OAuth2:
    declared: dict[str, Any] = {
        "grant": "refresh_token",
        "token_url": "token_url",
        "client_id": "client_id",
        "client_secret": "client_secret",
        "refresh_token": "refresh_token",
        "base_url": "base_url",
    }
    return OAuth2(**(declared | given))


def pos_package(sign_in: object, connection: type[fc.Settings] = PosConnection) -> ConnectorPackage:
    return ConnectorPackage(POS, system="POS", connection=connection, sign_in=sign_in)  # pyright: ignore[reportArgumentType] - what the test gives


def refusal(make: Callable[[], object]) -> fc.FlowCodeError:
    with pytest.raises(fc.FlowCodeError) as refused:
        make()
    return refused.value


def test_a_package_names_how_its_connection_signs_in():
    sign_in = by_refresh_token(scope="scope", auth_scheme="Zoho-oauthtoken")

    assert pos_package(sign_in).sign_in is sign_in


def test_a_package_without_a_sign_in_has_none():
    assert ConnectorPackage(POS, system="POS", connection=PosConnection).sign_in is None


def test_a_sign_in_sends_a_bearer_token_with_the_client_in_a_basic_header_by_default():
    sign_in = by_refresh_token()

    assert (sign_in.client_auth, sign_in.auth_scheme, sign_in.scope) == ("basic", "Bearer", None)


def test_a_client_credentials_grant_needs_no_refresh_token():
    assert pos_package(by_refresh_token(grant="client_credentials", refresh_token=None)).sign_in is not None


@pytest.mark.parametrize(
    ("given", "code"),
    [
        ({"grant": "password"}, "bad-sign-in-grant"),
        ({"client_auth": "jwt"}, "bad-client-auth"),
        ({"auth_scheme": "Bearer x"}, "bad-auth-scheme"),
        ({"auth_scheme": ""}, "bad-auth-scheme"),
        ({"refresh_token": None}, "sign-in-without-refresh-token"),
    ],
    ids=["grant", "client-auth", "scheme-with-a-space", "no-scheme", "no-refresh-token"],
)
def test_a_sign_in_the_hub_cannot_make_is_refused(given: dict[str, Any], code: str):
    assert refusal(lambda: by_refresh_token(**given)).code == code


@pytest.mark.parametrize(
    ("given", "code"),
    [
        ({"token_url": "token_address"}, "sign-in-field-unknown"),
        ({"client_secret": fc.Secret("client-secret")}, "sign-in-field-unknown"),
        ({"client_secret": "client_id"}, "sign-in-secret-not-secret"),
        ({"refresh_token": "scope"}, "sign-in-secret-not-secret"),
        ({"token_url": "client_secret"}, "sign-in-field-not-text"),
        ({"base_url": "page_size"}, "sign-in-field-not-text"),
        ({"scope": "refresh_token"}, "sign-in-field-not-text"),
        ({"client_id": "page_size"}, "sign-in-field-not-text"),
    ],
    ids=[
        "unknown",
        "not-a-name",
        "client-secret",
        "refresh-token",
        "token-address",
        "base-address",
        "scope",
        "client-id",
    ],
)
def test_a_sign_in_naming_the_wrong_kind_of_field_is_refused(given: dict[str, Any], code: str):
    assert refusal(lambda: pos_package(by_refresh_token(**given))).code == code


def test_a_client_id_may_be_a_secret():
    class SecretClient(PosConnection):
        """A POS side whose client id is kept as a secret."""

        api_key: fc.Secret = fc.Secret("api-key")

    assert pos_package(by_refresh_token(client_id="api_key"), SecretClient).sign_in is not None


def test_a_client_secret_kept_as_a_plain_setting_is_refused_saying_it_must_be_a_secret():
    made = refusal(lambda: pos_package(by_refresh_token(client_secret="client_id")))

    assert "the client secret of the sign-in must be a secret" in made.message


class WithAccessToken(PosConnection):
    """A POS side that declares the access token itself."""

    access_token: fc.Secret = fc.Secret("pos-token")


class WithAccessTokenSecret(PosConnection):
    """A POS side whose secret is named as the access token the hub gives."""

    token: fc.Secret = fc.Secret("access_token")


@pytest.mark.parametrize("connection", [WithAccessToken, WithAccessTokenSecret], ids=["field", "secret"])
def test_a_connection_declaring_the_access_token_is_refused(connection: type[fc.Settings]):
    made = refusal(lambda: pos_package(by_refresh_token(), connection))

    assert (made.code, "the access token is the hub's to give" in made.message) == ("access-token-reserved", True)


def test_a_package_without_a_sign_in_may_declare_an_access_token():
    assert ConnectorPackage(POS, system="POS", connection=WithAccessToken).sign_in is None


def test_a_sign_in_that_is_not_an_oauth2_declaration_is_refused():
    assert refusal(lambda: pos_package({"grant": "refresh_token"})).code == "sign-in-not-oauth2"


def test_a_sign_in_is_kept_as_the_names_of_its_fields():
    assert by_refresh_token(grant="client_credentials", refresh_token=None).as_json() == {
        "grant": "client_credentials",
        "token_url": "token_url",
        "client_id": "client_id",
        "client_secret": "client_secret",
        "refresh_token": None,
        "scope": None,
        "client_auth": "basic",
        "auth_scheme": "Bearer",
        "base_url": "base_url",
    }


def test_a_connections_schema_marks_the_fields_of_its_sign_in():
    properties = by_refresh_token().marked(PosConnection.schema())["properties"]

    assert [name for name, schema in properties.items() if schema.get("x-fcon-sign-in")] == [
        "base_url",
        "token_url",
        "client_id",
        "client_secret",
        "refresh_token",
    ]


def test_a_marked_schema_keeps_each_fields_description():
    properties = by_refresh_token().marked(PosConnection.schema())["properties"]

    assert properties["client_secret"] == {
        "type": "string",
        "writeOnly": True,
        "x-fcon-secret": "client-secret",
        "x-fcon-sign-in": True,
    }


def test_the_fields_of_a_schema_say_which_are_text_and_which_secrets():
    assert fields_of_schema(PosConnection.schema())["client_secret"] == ConnectionField(
        "client_secret", is_text=False, secret="client-secret"
    )


def test_an_optional_text_setting_is_text():
    assert fields_of_schema(PosConnection.schema())["scope"].is_text


@pytest.mark.parametrize(
    "schema",
    [None, {"properties": ["token_url"]}, {"properties": {"token_url": "string"}}],
    ids=["none", "properties-not-an-object", "property-not-an-object"],
)
def test_a_schema_spelled_wrong_has_no_fields(schema: object):
    assert fields_of_schema(schema) == {}


def test_a_sign_in_read_back_from_the_catalog_is_the_one_declared():
    sign_in = by_refresh_token(scope="scope", client_auth="body")

    assert OAuth2.from_json(sign_in.as_json(), "shop-flows.invoices") == sign_in


@pytest.mark.parametrize(
    "spelled",
    [
        ["refresh_token"],
        {"grant": "refresh_token"},
        by_refresh_token().as_json() | {"audience": "pos"},
        by_refresh_token().as_json() | {"token_url": 7},
        by_refresh_token().as_json() | {"client_id": None},
    ],
    ids=["not-an-object", "parts-missing", "a-part-unknown", "a-name-not-text", "a-needed-name-missing"],
)
def test_a_sign_in_spelled_wrong_in_the_catalog_is_refused(spelled: object):
    made = refusal(lambda: OAuth2.from_json(spelled, "shop-flows.invoices"))

    assert (made.code, made.where) == ("bad-sign-in", "shop-flows.invoices")


def test_a_sign_in_in_the_catalog_with_an_unknown_grant_is_refused():
    spelled = by_refresh_token().as_json() | {"grant": "password"}

    assert refusal(lambda: OAuth2.from_json(spelled, "shop-flows.invoices")).code == "bad-sign-in-grant"


def test_the_worker_alone_is_given_every_field_of_the_sign_in_but_the_base_address():
    assert by_refresh_token(scope="page_size").worker_only() == frozenset(
        {"token_url", "client_id", "client_secret", "refresh_token", "page_size"}
    )


def test_a_write_side_using_the_read_sides_client_is_kept_in_the_catalog():
    assert by_refresh_token(write_uses_read_client=True).as_json()["write_uses_read_client"] is True


def test_a_sign_in_whose_sides_keep_their_own_clients_is_kept_as_before():
    assert "write_uses_read_client" not in by_refresh_token().as_json()


def test_a_write_side_using_the_read_sides_client_is_read_back_from_the_catalog():
    sign_in = by_refresh_token(write_uses_read_client=True)

    assert OAuth2.from_json(sign_in.as_json(), "shop-flows.invoices") == sign_in


@pytest.mark.parametrize("value", ["yes", None, 1])
def test_a_write_side_using_the_read_sides_client_spelled_as_no_yes_or_no_is_refused(value: object):
    spelled = by_refresh_token().as_json() | {"write_uses_read_client": value}

    assert refusal(lambda: OAuth2.from_json(spelled, "shop-flows.invoices")).code == "bad-sign-in"


@pytest.mark.parametrize("value", ["false", 1, None])
def test_a_write_side_using_the_read_sides_client_given_as_no_yes_or_no_is_refused_when_declared(value: object):
    assert refusal(lambda: by_refresh_token(write_uses_read_client=value)).code == "bad-write-uses-read-client"
