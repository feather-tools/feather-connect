"""Recording a package version whose connectors sign in with OAuth2 (spec: oauth2-sign-in; oauth2-tokens design decision 1).

The definitions file comes from code that is not trusted, so each connector's `sign_in` is
checked again by the kit's rules, and against the marks in its settings schema; one connection
signs in one way across the version and the other packages in the code (issue 88, A5).
"""

from collections.abc import Callable
from typing import Any

import pytest

import fcon_sdk as fc
from fcon_sdk.kit import OAuth2
from fcon_server.catalog.definitions import PackageDefinitions, read_definitions
from fcon_server.catalog.listing import list_catalog
from fcon_server.catalog.recording import record
from fcon_server.catalog.sign_ins import SignInConflictError, SignInDeclarationError
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role

pytestmark = pytest.mark.database


class PosConnection(fc.Settings):
    """What an operator sets for a side of a POS: its addresses, its client details, its refresh token."""

    base_url: str = "https://pos.example.test/api"
    token_url: str = "https://pos.example.test/oauth/token"
    client_id: str = "shop-client"
    client_secret: fc.Secret = fc.Secret("client-secret")
    refresh_token: fc.Secret = fc.Secret("refresh-token")
    address: str = "https://accounts.pos.example.test/oauth/token"  # another token address
    page_size: int = 100


BY_REFRESH_TOKEN = OAuth2(
    grant="refresh_token",
    token_url="token_url",
    client_id="client_id",
    client_secret="client_secret",
    refresh_token="refresh_token",
    base_url="base_url",
)
AT_ANOTHER_ADDRESS = OAuth2(
    grant="refresh_token",
    token_url="address",
    client_id="client_id",
    client_secret="client_secret",
    refresh_token="refresh_token",
    base_url="base_url",
)


def connector(
    sign_in: OAuth2 | None = BY_REFRESH_TOKEN, connection: str = "shop-pos", side: str = "read"
) -> dict[str, Any]:
    """A connector bound from the POS package, as the kit writes it, signing in by `sign_in` (none: no sign-in)."""
    schema = PosConnection.schema() if sign_in is None else sign_in.marked(PosConnection.schema())
    written: dict[str, Any] = {
        "class": "pos.Invoices",
        "described": {},
        "settings_schema": schema,
        "connection": connection,
        "side": side,
    }
    return written if sign_in is None else written | {"sign_in": sign_in.as_json()}


def flows(package: str, version: str = "1.0", **connectors: dict[str, Any]) -> PackageDefinitions:
    """`package`'s datasets, one per keyword, each read through its connector."""
    datasets = [{"name": f"{package}.{name}", "key": ["id"], "source": each} for name, each in connectors.items()]
    return read_definitions({"package": package, "version": version, "datasets": datasets})


def developer(context: Context) -> Caller:
    return Caller(context, Role.DEVELOPER)


def recorded_names(store: Store, context: Context) -> list[str]:
    return [entry.name for entry in list_catalog(store, Caller(context, Role.VIEWER))]


def test_a_version_whose_connector_signs_in_is_recorded(store: Store, tenant: Context):
    record(store, developer(tenant), flows("shop-flows", invoices=connector()))

    assert recorded_names(store, tenant) == ["shop-flows.invoices"]


def test_a_sign_in_spelled_wrong_is_refused_writing_nothing(store: Store, tenant: Context):
    spelled_wrong = connector() | {"sign_in": {"grant": "refresh_token"}}

    with pytest.raises(SignInDeclarationError) as refused:
        record(store, developer(tenant), flows("shop-flows", invoices=spelled_wrong))

    assert (refused.value.code, recorded_names(store, tenant)) == ("bad-sign-in", [])


def test_a_client_secret_kept_as_a_plain_setting_is_refused_saying_it_must_be_a_secret(store: Store, tenant: Context):
    plain = connector()
    plain["settings_schema"]["properties"]["client_secret"] = {"type": "string", "x-fcon-sign-in": True}

    with pytest.raises(SignInDeclarationError) as refused:
        record(store, developer(tenant), flows("shop-flows", invoices=plain))

    assert "shop-flows.invoices: the client secret of the sign-in must be a secret" in str(refused.value)


def test_a_connection_declaring_the_access_token_is_refused(store: Store, tenant: Context):
    declaring = connector()
    declaring["settings_schema"]["properties"]["access_token"] = {"type": "string", "x-fcon-secret": "pos-token"}

    with pytest.raises(SignInDeclarationError) as refused:
        record(store, developer(tenant), flows("shop-flows", invoices=declaring))

    assert refused.value.code == "access-token-reserved"


def test_a_sign_in_field_left_unmarked_is_refused(store: Store, tenant: Context):
    unmarked = connector()
    del unmarked["settings_schema"]["properties"]["refresh_token"]["x-fcon-sign-in"]

    with pytest.raises(SignInDeclarationError) as refused:
        record(store, developer(tenant), flows("shop-flows", invoices=unmarked))

    assert (refused.value.code, "refresh_token" in str(refused.value)) == ("sign-in-field-not-marked", True)


def test_a_field_marked_that_the_sign_in_does_not_name_is_refused(store: Store, tenant: Context):
    marked = connector()
    marked["settings_schema"]["properties"]["page_size"]["x-fcon-sign-in"] = True

    with pytest.raises(SignInDeclarationError) as refused:
        record(store, developer(tenant), flows("shop-flows", invoices=marked))

    assert refused.value.code == "sign-in-field-not-marked"


def test_a_second_package_signing_in_to_the_connection_another_way_is_refused(store: Store, tenant: Context):
    record(store, developer(tenant), flows("shop-flows", invoices=connector()))

    with pytest.raises(SignInConflictError) as refused:
        record(store, developer(tenant), flows("stock-flows", stock=connector(AT_ANOTHER_ADDRESS)))

    assert str(refused.value) == "shop-pos already signs in another way in shop-flows"
    assert recorded_names(store, tenant) == ["shop-flows.invoices"]


def test_a_second_package_signing_in_to_the_connection_the_same_way_is_recorded(store: Store, tenant: Context):
    record(store, developer(tenant), flows("shop-flows", invoices=connector()))

    assert not record(store, developer(tenant), flows("stock-flows", stock=connector(side="write"))).already


def test_a_second_package_using_the_connection_without_signing_in_is_refused(store: Store, tenant: Context):
    record(store, developer(tenant), flows("shop-flows", invoices=connector()))

    with pytest.raises(SignInConflictError):
        record(store, developer(tenant), flows("stock-flows", stock=connector(None)))


def test_a_package_signing_in_to_a_connection_another_package_uses_without_is_refused(store: Store, tenant: Context):
    record(store, developer(tenant), flows("shop-flows", invoices=connector(None)))

    with pytest.raises(SignInConflictError) as refused:
        record(store, developer(tenant), flows("stock-flows", stock=connector()))

    assert str(refused.value) == "shop-pos already signs in another way in shop-flows"


def test_a_package_signing_in_to_another_connection_is_recorded(store: Store, tenant: Context):
    record(store, developer(tenant), flows("shop-flows", invoices=connector()))

    stock = connector(AT_ANOTHER_ADDRESS, connection="stock-pos")

    assert not record(store, developer(tenant), flows("stock-flows", stock=stock)).already


def test_a_packages_next_version_may_sign_in_another_way(store: Store, tenant: Context):
    record(store, developer(tenant), flows("shop-flows", invoices=connector()))

    assert not record(
        store, developer(tenant), flows("shop-flows", "2.0", invoices=connector(AT_ANOTHER_ADDRESS))
    ).already


def test_a_connection_a_package_no_longer_uses_may_sign_in_another_way(store: Store, tenant: Context):
    record(store, developer(tenant), flows("shop-flows", invoices=connector()))
    record(store, developer(tenant), flows("shop-flows", "2.0"))

    assert not record(store, developer(tenant), flows("stock-flows", stock=connector(AT_ANOTHER_ADDRESS))).already


def test_two_connectors_of_one_version_signing_in_to_a_connection_differently_are_refused(
    store: Store, tenant: Context
):
    with pytest.raises(SignInConflictError) as refused:
        record(
            store,
            developer(tenant),
            flows("shop-flows", invoices=connector(), refunds=connector(AT_ANOTHER_ADDRESS)),
        )

    assert str(refused.value) == "shop-pos already signs in another way in shop-flows"


def test_a_route_signing_in_another_way_than_another_packages_is_refused(store: Store, tenant: Context):
    record(store, developer(tenant), flows("shop-flows", invoices=connector()))
    prices = {
        "name": "stock-flows.prices",
        "dataset": "stock-flows.stock",
        "destination": connector(AT_ANOTHER_ADDRESS),
    }

    with pytest.raises(SignInConflictError):
        record(
            store, developer(tenant), read_definitions({"package": "stock-flows", "version": "1.0", "routes": [prices]})
        )


def table_of_stores(package: str, sign_in: OAuth2 | None) -> PackageDefinitions:
    """`package`'s invoices, read from a table of stores whose one row reads through the POS signing in by `sign_in`."""
    rows = [{"name": "store-01", "source": connector(sign_in)}]
    invoices = {
        "name": f"{package}.invoices",
        "key": ["id"],
        "source": None,
        "slices": {"field": "store", "rows": rows},
    }
    return read_definitions({"package": package, "version": "1.0", "datasets": [invoices]})


def test_a_table_row_signing_in_another_way_than_another_packages_is_refused(store: Store, tenant: Context):
    record(store, developer(tenant), flows("shop-flows", invoices=connector()))

    with pytest.raises(SignInConflictError):
        record(store, developer(tenant), table_of_stores("stock-flows", AT_ANOTHER_ADDRESS))


def test_another_packages_table_row_is_compared_with(store: Store, tenant: Context):
    record(store, developer(tenant), table_of_stores("shop-flows", BY_REFRESH_TOKEN))

    with pytest.raises(SignInConflictError):
        record(store, developer(tenant), flows("stock-flows", stock=connector(AT_ANOTHER_ADDRESS)))


def test_another_tenants_sign_in_is_never_compared_with(
    store: Store, tenant: Context, new_tenant: Callable[[], Context]
):
    record(store, developer(new_tenant()), flows("shop-flows", invoices=connector()))

    assert not record(store, developer(tenant), flows("stock-flows", stock=connector(AT_ANOTHER_ADDRESS))).already


def test_a_connector_naming_no_connection_is_checked_but_compared_with_nothing(store: Store, tenant: Context):
    unnamed = connector()
    del unnamed["connection"]

    assert not record(store, developer(tenant), flows("shop-flows", invoices=unnamed)).already


def test_a_schema_property_spelled_wrong_beside_a_sign_in_is_no_sign_in_field(store: Store, tenant: Context):
    spelled_wrong = connector()
    spelled_wrong["settings_schema"]["properties"]["note"] = "a text"

    assert not record(store, developer(tenant), flows("shop-flows", invoices=spelled_wrong)).already


def test_a_table_row_spelled_wrong_is_no_connector(store: Store, tenant: Context):
    rows: list[object] = ["store-01", {"name": "store-02", "source": connector()}]
    invoices = {
        "name": "shop-flows.invoices",
        "key": ["id"],
        "source": None,
        "slices": {"field": "store", "rows": rows},
    }

    assert not record(
        store, developer(tenant), read_definitions({"package": "shop-flows", "version": "1.0", "datasets": [invoices]})
    ).already
