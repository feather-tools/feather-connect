"""A task's connection values (connection-secrets decision 7).

A read or deliver task's host gets, for its connector's connection, the operator's values of the
plain fields that connector's schema has, as the environment's layer, and the secrets that schema
names, opened; a secret that cannot be opened is left out with a warning on `fcon.worker`.
"""

import logging
from collections.abc import Callable

import psycopg
import pytest
from connections_kit import (
    API_KEY,
    ERP,
    INVOICES,
    KEY_TEXT,
    OTHER_BASE_ADDRESS,
    OTHER_KEY_TEXT,
    READ_KEY,
    SECRET_VALUE,
    TILL,
    WRITE_KEY,
    WRITE_KEY_VALUE,
    ErpSettings,
    ErpWriteSettings,
    developer,
    operator,
    shop,
    till_shop,
)

import fcon_sdk as fc
from fcon_sdk.kit import OAuth2
from fcon_server.catalog.definitions import PackageDefinitions, read_definitions
from fcon_server.catalog.recording import record
from fcon_server.connections.changing import Target, clear_setting, set_secret, set_setting
from fcon_server.connections.for_tasks import TaskValues, task_values
from fcon_server.connections.sealing import EncryptionKey, Place
from fcon_server.connections.tokens import SignInKit
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.worker.handing import connection_values

pytestmark = pytest.mark.database

KEY = EncryptionKey(KEY_TEXT)
TEST_ADDRESS = "https://erp-test.example.test/api"


@pytest.fixture
def recorded(store: Store, tenant: Context) -> Context:
    """A tenant where shop-flows 1.0 has been recorded, its source and destination both on `ERP`."""
    record(store, developer(tenant), shop(destination=ERP))
    return tenant


def test_a_connection_with_nothing_set_gives_no_values(store: Store, recorded: Context):
    assert task_values(store, recorded, ERP, ErpSettings.schema(), KEY) == TaskValues({"environment": {}}, {})


def test_the_operators_values_are_the_environments_layer(store: Store, recorded: Context):
    set_setting(store, operator(recorded), Target(ERP, "base_address"), TEST_ADDRESS)
    set_setting(store, operator(recorded), Target(ERP, "batch_size"), "250")

    values = task_values(store, recorded, ERP, ErpSettings.schema(), KEY)

    assert values.settings == {"environment": {"base_address": TEST_ADDRESS, "batch_size": "250"}}


def test_a_cleared_value_is_left_out(store: Store, recorded: Context):
    set_setting(store, operator(recorded), Target(ERP, "base_address"), TEST_ADDRESS)
    clear_setting(store, operator(recorded), Target(ERP, "base_address"))

    assert task_values(store, recorded, ERP, ErpSettings.schema(), KEY).settings == {"environment": {}}


def test_another_connectors_fields_are_left_out(store: Store, recorded: Context):
    set_setting(store, operator(recorded), Target(ERP, "timeout_s"), "60")
    set_setting(store, operator(recorded), Target(ERP, "client_id"), "trial-client")

    assert task_values(store, recorded, ERP, ErpWriteSettings.schema(), KEY).settings == {
        "environment": {"timeout_s": "60"}
    }


def test_the_secrets_the_schema_names_are_given_opened(store: Store, recorded: Context):
    set_secret(store, operator(recorded), Target(ERP, API_KEY), SECRET_VALUE, key=KEY)

    assert task_values(store, recorded, ERP, ErpSettings.schema(), KEY).secrets == {API_KEY: SECRET_VALUE}


def test_another_connectors_secrets_are_left_out(store: Store, recorded: Context):
    set_secret(store, operator(recorded), Target(ERP, API_KEY), SECRET_VALUE, key=KEY)
    set_secret(store, operator(recorded), Target(ERP, WRITE_KEY), "wr1te-key-0f-the-trial", key=KEY)

    assert task_values(store, recorded, ERP, ErpWriteSettings.schema(), KEY).secrets == {
        WRITE_KEY: "wr1te-key-0f-the-trial"
    }


def test_another_connections_values_are_left_out(store: Store, recorded: Context):
    set_setting(store, operator(recorded), Target(ERP, "base_address"), TEST_ADDRESS)
    set_secret(store, operator(recorded), Target(ERP, API_KEY), SECRET_VALUE, key=KEY)

    assert task_values(store, recorded, "erp-other", ErpSettings.schema(), KEY) == TaskValues({"environment": {}}, {})


def test_another_tenants_values_are_left_out(store: Store, recorded: Context, new_tenant: Callable[[], Context]):
    set_secret(store, operator(recorded), Target(ERP, API_KEY), SECRET_VALUE, key=KEY)
    set_setting(store, operator(recorded), Target(ERP, "base_address"), TEST_ADDRESS)

    assert task_values(store, new_tenant(), ERP, ErpSettings.schema(), KEY) == TaskValues({"environment": {}}, {})


def test_a_connector_without_settings_gets_no_values(store: Store, recorded: Context):
    set_setting(store, operator(recorded), Target(ERP, "base_address"), TEST_ADDRESS)

    assert task_values(store, recorded, ERP, None, KEY) == TaskValues({"environment": {}}, {})


def test_without_the_key_a_secret_is_left_out_with_a_warning(
    store: Store, recorded: Context, caplog: pytest.LogCaptureFixture
):
    set_secret(store, operator(recorded), Target(ERP, API_KEY), SECRET_VALUE, key=KEY)

    with caplog.at_level(logging.WARNING, logger="fcon.worker"):
        values = task_values(store, recorded, ERP, ErpSettings.schema(), None)

    [line] = [each.getMessage() for each in caplog.records if each.name == "fcon.worker"]
    assert values.secrets == {}
    assert all(word in line for word in (ERP, API_KEY, "FCON_ENCRYPTION_KEY"))


def test_a_secret_sealed_under_another_key_is_left_out_with_a_warning(
    store: Store, recorded: Context, caplog: pytest.LogCaptureFixture
):
    set_secret(store, operator(recorded), Target(ERP, API_KEY), SECRET_VALUE, key=EncryptionKey(OTHER_KEY_TEXT))

    with caplog.at_level(logging.WARNING, logger="fcon.worker"):
        values = task_values(store, recorded, ERP, ErpSettings.schema(), KEY)

    [line] = [each.getMessage() for each in caplog.records if each.name == "fcon.worker"]
    assert values.secrets == {}
    assert all(word in line for word in (ERP, API_KEY, "another key"))
    assert SECRET_VALUE not in caplog.text


def test_a_source_resolves_the_values_it_is_handed(store: Store, recorded: Context):
    set_setting(store, operator(recorded), Target(ERP, "base_address"), TEST_ADDRESS)
    set_setting(store, operator(recorded), Target(ERP, "client_id"), "trial-client")
    set_secret(store, operator(recorded), Target(ERP, API_KEY), SECRET_VALUE, key=KEY)
    handed = task_values(store, recorded, ERP, ErpSettings.schema(), KEY)

    resolved = ErpSettings.resolve(environment=handed.settings["environment"], secrets=handed.secrets).values

    assert (resolved.base_address, resolved.client_id, resolved.api_key.reveal()) == (
        TEST_ADDRESS,
        "trial-client",
        SECRET_VALUE,
    )


def test_a_destination_resolves_the_values_it_is_handed(store: Store, recorded: Context):
    set_setting(store, operator(recorded), Target(ERP, "client_id"), "trial-client")
    set_secret(store, operator(recorded), Target(ERP, WRITE_KEY), "wr1te-key-0f-the-trial", key=KEY)
    handed = task_values(store, recorded, ERP, ErpWriteSettings.schema(), KEY)

    resolved = ErpWriteSettings.resolve(environment=handed.settings["environment"], secrets=handed.secrets).values

    assert (resolved.base_address, resolved.write_key.reveal()) == (OTHER_BASE_ADDRESS, "wr1te-key-0f-the-trial")


def test_task_values_never_show_a_secret_in_their_repr():
    values = TaskValues({"environment": {}}, {API_KEY: SECRET_VALUE})

    assert SECRET_VALUE not in repr(values)


@pytest.fixture
def till(store: Store, tenant: Context) -> Context:
    """A tenant where shop-flows 1.0 has been recorded, reading and writing through the till package's connection."""
    record(store, developer(tenant), till_shop())
    return tenant


def test_a_side_gets_its_own_settings_without_the_prefix(store: Store, till: Context):
    set_setting(store, operator(till), Target(TILL, "read.base_address"), TEST_ADDRESS)
    set_setting(store, operator(till), Target(TILL, "write.base_address"), OTHER_BASE_ADDRESS)

    values = task_values(store, till, TILL, ErpSettings.schema(), KEY, side="read")

    assert values.settings == {"environment": {"base_address": TEST_ADDRESS}}


def test_a_side_gets_its_own_secrets_without_the_prefix(store: Store, till: Context):
    set_secret(store, operator(till), Target(TILL, f"read.{API_KEY}"), READ_KEY, key=KEY)
    set_secret(store, operator(till), Target(TILL, f"write.{API_KEY}"), WRITE_KEY_VALUE, key=KEY)

    assert task_values(store, till, TILL, ErpSettings.schema(), KEY, side="write").secrets == {API_KEY: WRITE_KEY_VALUE}


def test_a_read_is_never_given_the_write_sides_secret(store: Store, till: Context):
    set_secret(store, operator(till), Target(TILL, f"write.{API_KEY}"), WRITE_KEY_VALUE, key=KEY)

    assert task_values(store, till, TILL, ErpSettings.schema(), KEY, side="read") == TaskValues({"environment": {}}, {})


def test_a_sides_secret_is_sealed_under_its_sides_name(store: Store, till: Context, database_url: str):
    set_secret(store, operator(till), Target(TILL, f"read.{API_KEY}"), READ_KEY, key=KEY)
    with psycopg.connect(database_url) as connection:
        row = connection.execute(
            "SELECT sealed, key_id FROM fcon.connection_secret WHERE tenant_id = %s AND secret = %s",
            (till.tenant_id, f"read.{API_KEY}"),
        ).fetchone()
    assert row is not None

    assert KEY.open(bytes(row[0]), row[1], Place(till.tenant_id, TILL, f"read.{API_KEY}")) == READ_KEY


def test_a_task_of_a_packages_stream_is_handed_its_read_side(store: Store, till: Context):
    set_secret(store, operator(till), Target(TILL, f"read.{API_KEY}"), READ_KEY, key=KEY)
    set_secret(store, operator(till), Target(TILL, f"write.{API_KEY}"), WRITE_KEY_VALUE, key=KEY)
    invoices = next(each.body for each in till_shop().definitions if each.name == INVOICES)

    values = connection_values(store, till, invoices, SignInKit(KEY))

    assert isinstance(values, TaskValues)
    assert values.secrets == {API_KEY: READ_KEY}


def orders_signed_with(secret: str | None, version: str = "1.0") -> PackageDefinitions:
    """orders-flows at `version`: pushed orders on `ERP`, sent by a webhook signed with `secret`; None declares none."""
    source: dict[str, object] = {"class": "shop.Orders", "described": {}, "settings_schema": None, "connection": ERP}
    change = {"kind": "events", "secret": secret, "signature": "hmac-sha256"}
    dataset: dict[str, object] = {
        "name": "orders-flows.orders",
        "key": ["order_id"],
        "source": source,
        "change": change,
    }
    datasets = [] if secret is None else [dataset]
    return read_definitions(
        {"package": "orders-flows", "version": version, "flows": [], "datasets": datasets, "routes": []}
    )


def test_a_secret_that_is_also_a_webhooks_is_never_given_to_a_host(
    store: Store, recorded: Context, caplog: pytest.LogCaptureFixture
):
    record(store, developer(recorded), orders_signed_with(API_KEY))
    set_secret(store, operator(recorded), Target(ERP, API_KEY), SECRET_VALUE, key=KEY)

    with caplog.at_level(logging.WARNING, logger="fcon.worker"):
        values = task_values(store, recorded, ERP, ErpSettings.schema(), KEY)

    [line] = [each.getMessage() for each in caplog.records if each.name == "fcon.worker"]
    assert values.secrets == {}
    assert all(word in line for word in (ERP, API_KEY, "webhook"))


@pytest.mark.parametrize("later", ["the-new-webhook", None], ids=["renamed", "retired"])
def test_a_secret_once_a_webhooks_is_never_given_to_a_host(
    store: Store, recorded: Context, caplog: pytest.LogCaptureFixture, later: str | None
):
    record(store, developer(recorded), orders_signed_with(API_KEY))
    record(store, developer(recorded), orders_signed_with(later, version="2.0"))
    set_secret(store, operator(recorded), Target(ERP, API_KEY), SECRET_VALUE, key=KEY)

    assert task_values(store, recorded, ERP, ErpSettings.schema(), KEY).secrets == {}


def test_a_sides_fields_the_worker_alone_signs_in_with_are_left_out(store: Store, till: Context):
    set_setting(store, operator(till), Target(TILL, "read.client_id"), "shop-client")
    set_setting(store, operator(till), Target(TILL, "read.base_address"), TEST_ADDRESS)
    set_secret(store, operator(till), Target(TILL, f"read.{API_KEY}"), READ_KEY, key=KEY)

    values = task_values(
        store, till, TILL, ErpSettings.schema(), KEY, side="read", worker_only=frozenset({"client_id", "api_key"})
    )

    assert values == TaskValues({"environment": {"base_address": TEST_ADDRESS}}, {})


# -- a sign-in secret, whatever a later version declares (oauth2-tokens, design decision 6; A1) -------------


class PosConnection(fc.Settings):
    """A POS's side as its package declares it: its addresses, its client details, its refresh token."""

    token_url: str = "https://pos.example.test/oauth/token"
    base_url: str = "https://pos.example.test/api"
    client_id: str = "shop-client"
    client_secret: fc.Secret = fc.Secret("client-secret")
    refresh_token: fc.Secret = fc.Secret("refresh-token")


SIGNS_IN = OAuth2(
    grant="refresh_token",
    token_url="token_url",
    client_id="client_id",
    client_secret="client_secret",
    refresh_token="refresh_token",
    base_url="base_url",
)


def pos_flows(version: str, sign_in: OAuth2 | None) -> PackageDefinitions:
    """shop-flows reading invoices on the read side of "shop-pos", signing in by `sign_in` (none: declaring no sign-in)."""
    schema = PosConnection.schema() if sign_in is None else sign_in.marked(PosConnection.schema())
    source: dict[str, object] = {
        "class": "pos.Invoices",
        "described": {},
        "settings_schema": schema,
        "connection": "shop-pos",
        "side": "read",
    }
    if sign_in is not None:
        source["sign_in"] = sign_in.as_json()
    dataset = {"name": "shop-flows.invoices", "key": ["id"], "source": source}
    return read_definitions({"package": "shop-flows", "version": version, "datasets": [dataset]})


def test_a_sign_in_secret_is_never_handed_to_a_version_that_no_longer_signs_in(store: Store, tenant: Context):
    record(store, developer(tenant), pos_flows("1.0", SIGNS_IN))
    set_secret(store, operator(tenant), Target("shop-pos", "read.client-secret"), "cl13nt-s3cr3t", key=KEY)
    later = pos_flows("2.0", None)
    record(store, developer(tenant), later)

    values = connection_values(store, tenant, later.definitions[0].body, SignInKit(KEY))

    assert isinstance(values, TaskValues) and values.secrets == {}
