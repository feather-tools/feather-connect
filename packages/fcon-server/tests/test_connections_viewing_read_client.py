"""Seeing a connection whose write side takes the read side's client (spec: sap-s4-cpi-connector; issue 218).

write-side-read-client design decisions 1 and 2, as `show_connection` gives them to the page and
`fcon connections show`: the write side's unset client id shows the read side's, its source "read
side"; its unset client secret shows as the read side's while that was saved for the write side's
addresses, else as the read side's being for other addresses; its own client secret may be
cleared; and the write side's Sign-in says when both sides use one client id. No secret's value
is read.
"""

import pytest
from connections_kit import operator, recorder
from read_client_kit import (
    ERP,
    OTHER_TOKEN_URL,
    READ_CLIENT,
    TOKEN_URL,
    WRITE_CLIENT,
    WRITE_SECRET,
    ErpConnection,
    ErpWithClient,
    ErpWithSecretClient,
    declared,
    given_erp,
    set_secret_value,
    set_value,
    shop,
)

from fcon_server.catalog.recording import record
from fcon_server.connections.shown_values import ShownSecret, ShownSetting, Source
from fcon_server.connections.viewing import ShownConnection, show_connection
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database


def shown(store: Store, context: Context) -> ShownConnection:
    return show_connection(store, operator(context), ERP)


def setting(connection: ShownConnection, name: str) -> ShownSetting:
    return next(each for each in connection.settings if each.setting == name)


def secret(connection: ShownConnection, name: str) -> ShownSecret:
    return next(each for each in connection.secrets if each.secret == name)


def write_same_client(connection: ShownConnection) -> bool:
    return next(each for each in connection.sign_ins if each.side == "write").same_client


def test_the_write_sides_unset_client_id_shows_the_read_sides(store: Store, tenant: Context):
    given_erp(store, tenant)

    client_id = setting(shown(store, tenant), "write.client_id")

    assert (client_id.value, client_id.source) == (READ_CLIENT, Source.READ_SIDE)


def test_the_write_sides_own_client_id_may_be_cleared_back_to_the_read_sides(store: Store, tenant: Context):
    given_erp(store, tenant)
    set_value(store, tenant, "write.client_id", WRITE_CLIENT)

    client_id = setting(shown(store, tenant), "write.client_id")

    assert (client_id.value, client_id.source, client_id.has_default) == (WRITE_CLIENT, Source.OPERATOR, True)


def test_a_client_id_the_code_gives_shows_as_the_codes(store: Store, tenant: Context):
    given_erp(store, tenant, connection=ErpWithClient)

    assert setting(shown(store, tenant), "write.client_id").source is Source.CODE


def test_the_write_sides_unset_client_secret_shows_as_the_read_sides(store: Store, tenant: Context):
    given_erp(store, tenant)

    client_secret = secret(shown(store, tenant), "write.client-secret")

    assert (client_secret.is_set, client_secret.from_read_side) == (False, True)


def test_a_write_side_at_another_token_address_shows_the_read_sides_secret_as_for_other_addresses(
    store: Store, tenant: Context
):
    given_erp(store, tenant)
    set_value(store, tenant, "write.token_url", OTHER_TOKEN_URL)

    client_secret = secret(shown(store, tenant), "write.client-secret")

    assert (client_secret.from_read_side, client_secret.read_side_elsewhere) == (False, True)


def test_the_write_sides_own_client_secret_may_be_cleared(store: Store, tenant: Context):
    given_erp(store, tenant)
    set_secret_value(store, tenant, "write.client-secret", WRITE_SECRET)

    client_secret = secret(shown(store, tenant), "write.client-secret")

    assert (client_secret.is_set, client_secret.from_read_side, client_secret.can_clear) == (True, False, True)


def test_the_read_sides_client_secret_may_not_be_cleared(store: Store, tenant: Context):
    given_erp(store, tenant)

    assert not secret(shown(store, tenant), "read.client-secret").can_clear


def test_a_write_side_whose_package_keeps_the_sides_apart_shows_only_its_own(store: Store, tenant: Context):
    given_erp(store, tenant, declared(write_uses_read_client=False))

    connection = shown(store, tenant)

    client_secret = secret(connection, "write.client-secret")
    assert (setting(connection, "write.client_id").source, client_secret.from_read_side) == (Source.CODE, False)


def test_the_read_sides_secret_taken_counts_as_set(store: Store, tenant: Context):
    given_erp(store, tenant)

    assert shown(store, tenant).secrets_count == (2, 2)


def test_the_write_side_taking_the_read_sides_client_signs_in_with_the_same_client(store: Store, tenant: Context):
    given_erp(store, tenant)

    assert write_same_client(shown(store, tenant))


def test_a_write_side_with_its_own_client_signs_in_with_another(store: Store, tenant: Context):
    given_erp(store, tenant)
    set_value(store, tenant, "write.client_id", WRITE_CLIENT)

    assert not write_same_client(shown(store, tenant))


def test_both_sides_given_one_client_id_sign_in_with_the_same_client(store: Store, tenant: Context):
    given_erp(store, tenant, declared(write_uses_read_client=False))
    set_value(store, tenant, "write.client_id", READ_CLIENT)

    assert write_same_client(shown(store, tenant))


def test_the_read_sides_sign_in_never_says_same_client(store: Store, tenant: Context):
    given_erp(store, tenant)

    assert not next(each for each in shown(store, tenant).sign_ins if each.side == "read").same_client


def test_a_write_side_set_alone_never_says_same_client(store: Store, tenant: Context):
    record(store, recorder(tenant), shop(declared(), ErpWithClient))
    set_value(store, tenant, "write.token_url", TOKEN_URL)

    assert [each.same_client for each in shown(store, tenant).sign_ins] == [False]


def test_the_write_sides_client_id_shows_not_set_while_the_read_side_has_none(store: Store, tenant: Context):
    record(store, recorder(tenant), shop(declared(), ErpConnection))
    set_value(store, tenant, "write.token_url", TOKEN_URL)

    assert setting(shown(store, tenant), "write.client_id").source is not Source.READ_SIDE


def test_a_client_id_kept_as_a_secret_never_says_same_client(store: Store, tenant: Context):
    record(store, recorder(tenant), shop(declared(), ErpWithSecretClient))
    for side in ("read", "write"):
        set_value(store, tenant, f"{side}.token_url", TOKEN_URL)

    assert [each.same_client for each in shown(store, tenant).sign_ins] == [False, False]
