"""Recording a package version whose connection offers a choice of sign-in (spec: sign-in-choice; ADR 0057).

The definitions file is not trusted: the choice is checked again by the kit's rules, and one
connection offers one choice across the packages in the code, as with one OAuth2 declaration.
"""

from typing import Any

import pytest
from choice_kit import BY_CLIENT_DETAILS, CHOICE, ORDERS, HttpSettings, connector, shop_api
from connections_kit import recorder

from fcon_sdk.kit import ApiKey, SignInChoice
from fcon_server.catalog.definitions import PackageDefinitions, read_definitions
from fcon_server.catalog.recording import record
from fcon_server.catalog.sign_ins import SignInConflictError, SignInDeclarationError
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database


def reading(source: dict[str, Any], package: str = "shop-flows") -> PackageDefinitions:
    datasets = [{"name": f"{package}.orders", "key": ["id"], "source": source}]
    return read_definitions({"package": package, "version": "1.0", "datasets": datasets})


def test_a_version_offering_a_choice_is_recorded(store: Store, tenant: Context):
    assert not record(store, recorder(tenant), shop_api()).already


def test_a_key_kept_as_a_plain_setting_is_refused_saying_it_must_be_a_secret(store: Store, tenant: Context):
    plain = connector("read")
    plain["settings_schema"]["properties"]["api_key"] = {"type": "string", "x-fcon-sign-in": True}

    with pytest.raises(SignInDeclarationError) as refused:
        record(store, recorder(tenant), reading(plain))

    said = "the API key of the sign-in must be a secret, and api_key is a plain setting"
    assert (refused.value.code, str(refused.value)) == ("sign-in-secret-not-secret", f"{ORDERS}: {said}")


@pytest.mark.parametrize("field", ["api_key", "client_auth", "sign_in"])
def test_a_field_of_the_choice_left_unmarked_is_refused(store: Store, tenant: Context, field: str):
    unmarked = connector("read")
    del unmarked["settings_schema"]["properties"][field]["x-fcon-sign-in"]

    with pytest.raises(SignInDeclarationError) as refused:
        record(store, recorder(tenant), reading(unmarked))

    assert (refused.value.code, field in str(refused.value)) == ("sign-in-field-not-marked", True)


def test_a_second_package_offering_another_choice_on_the_connection_is_refused(store: Store, tenant: Context):
    record(store, recorder(tenant), shop_api())
    other = SignInChoice(kinds={**CHOICE.kinds, "api_key": ApiKey(header="user")})

    with pytest.raises(SignInConflictError, match="shop-api already signs in another way in shop-flows"):
        record(store, recorder(tenant), reading(connector("read", choice=other), "stock-flows"))


def test_a_second_package_offering_the_same_choice_is_recorded(store: Store, tenant: Context):
    record(store, recorder(tenant), shop_api())

    assert not record(store, recorder(tenant), reading(connector("read"), "stock-flows")).already


def test_a_second_package_with_one_fixed_sign_in_on_the_connection_is_refused(store: Store, tenant: Context):
    record(store, recorder(tenant), shop_api())
    fixed = BY_CLIENT_DETAILS.in_force({})
    source = connector("read") | {"settings_schema": fixed.marked(HttpSettings.schema()), "sign_in": fixed.as_json()}

    with pytest.raises(SignInConflictError):
        record(store, recorder(tenant), reading(source, "stock-flows"))
