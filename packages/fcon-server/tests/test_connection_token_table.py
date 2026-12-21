"""The sign-in's tables and columns, as the migration makes them (oauth2-tokens design decisions 4, 8 and 9).

`fcon.connection_token` holds one row per tenant, connection and side, with its failure as text
from a fixed set and its keyed refresh-token hash unique per tenant where set; the connection's
secrets, the engine's tasks and the delivery ledger's attempts get one optional column each.
Each test writes raw rows in a transaction it rolls back.
"""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime

import psycopg
import pytest
from psycopg import errors, sql

from fcon_server.store.context import Context
from fcon_server.store.ids import new_id

pytestmark = pytest.mark.database

type Connection = psycopg.Connection[tuple[object, ...]]

AT = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
STAMPS = {
    "created_at": AT,
    "created_by": "system:test",
    "updated_at": AT,
    "updated_by": "system:test",
    "row_version": 1,
}
FAILURES = (
    "invalid_grant",
    "invalid_client",
    "invalid_scope",
    "unauthorized_client",
    "unsupported_grant_type",
    "invalid_request",
    "refused",
    "rejected",
    "short_lived",
    "address",
    "not_set",
    "other_address",
)


@pytest.fixture
def connection(database_url: str) -> Iterator[Connection]:
    with psycopg.connect(database_url) as connection:
        yield connection
        connection.rollback()


def add_token(database: Connection, tenant: Context, **values: object) -> None:
    """A row of `fcon.connection_token` for the read side of shop-pos, with `values` in place of its own."""
    row = {"tenant_id": tenant.tenant_id, "id": new_id(), "connection": "shop-pos", "side": "read", **STAMPS, **values}
    database.execute(
        sql.SQL("INSERT INTO fcon.connection_token ({}) VALUES ({})").format(
            sql.SQL(", ").join(sql.Identifier(column) for column in row),
            sql.SQL(", ").join(sql.Placeholder(column) for column in row),
        ),
        row,
    )


def test_a_new_row_starts_at_generation_zero_with_no_token_call_made(connection: Connection, tenant: Context):
    add_token(connection, tenant)

    row = connection.execute(
        "SELECT generation, recent_calls, token_id, failure FROM fcon.connection_token WHERE tenant_id = %s",
        (tenant.tenant_id,),
    ).fetchone()

    assert row == (0, [], None, None)


def test_a_side_has_one_row(connection: Connection, tenant: Context):
    add_token(connection, tenant)

    with pytest.raises(errors.UniqueViolation):
        add_token(connection, tenant)


def test_the_other_side_of_a_connection_has_a_row_of_its_own(connection: Connection, tenant: Context):
    add_token(connection, tenant)

    add_token(connection, tenant, side="write")


def test_a_side_other_than_read_or_write_is_refused(connection: Connection, tenant: Context):
    with pytest.raises(errors.CheckViolation):
        add_token(connection, tenant, side="both")


@pytest.mark.parametrize("failure", FAILURES)
def test_a_failure_the_hub_names_is_kept(connection: Connection, tenant: Context, failure: str):
    add_token(connection, tenant, failed_at=AT, failure=failure)


def test_a_failure_the_hub_does_not_name_is_refused(connection: Connection, tenant: Context):
    with pytest.raises(errors.CheckViolation):
        add_token(connection, tenant, failed_at=AT, failure="the system said: bad secret s3cr3t")


def test_a_failure_without_its_time_is_refused(connection: Connection, tenant: Context):
    with pytest.raises(errors.CheckViolation):
        add_token(connection, tenant, failure="refused")


def test_an_access_token_without_its_expiry_is_refused(connection: Connection, tenant: Context):
    with pytest.raises(errors.CheckViolation):
        add_token(connection, tenant, token_id=new_id(), access_sealed=b"sealed", access_key_id="k1")


def test_an_access_token_is_kept_with_its_id_key_and_expiry(connection: Connection, tenant: Context):
    add_token(connection, tenant, token_id=new_id(), access_sealed=b"sealed", access_key_id="k1", expires_at=AT)


@pytest.mark.parametrize("grant", ["refresh_token", "client_credentials"])
def test_a_new_refresh_token_keeps_the_grant_it_was_given_under(connection: Connection, tenant: Context, grant: str):
    add_token(connection, tenant, refresh_sealed=b"sealed", refresh_key_id="k1", refresh_grant=grant)


def test_a_grant_the_hub_does_not_know_is_refused(connection: Connection, tenant: Context):
    with pytest.raises(errors.CheckViolation):
        add_token(connection, tenant, refresh_sealed=b"sealed", refresh_key_id="k1", refresh_grant="password")


def test_one_refresh_token_on_two_sides_of_a_tenant_is_refused(connection: Connection, tenant: Context):
    add_token(connection, tenant, refresh_hash="h1", refresh_hash_key_id="k1")

    with pytest.raises(errors.UniqueViolation):
        add_token(connection, tenant, side="write", refresh_hash="h1", refresh_hash_key_id="k1")


def test_sides_without_a_refresh_token_hash_never_clash(connection: Connection, tenant: Context):
    add_token(connection, tenant)

    add_token(connection, tenant, side="write")
    add_token(connection, tenant, connection="shop-erp")


def test_another_tenants_side_may_hold_the_same_refresh_token(
    connection: Connection, tenant: Context, new_tenant: Callable[[], Context]
):
    add_token(connection, tenant, refresh_hash="h1", refresh_hash_key_id="k1")

    add_token(connection, new_tenant(), refresh_hash="h1", refresh_hash_key_id="k1")


def column(connection: Connection, table: str, name: str) -> tuple[object, ...] | None:
    """A column's type, whether it may be null, and its default."""
    return connection.execute(
        "SELECT data_type, is_nullable, column_default FROM information_schema.columns"
        " WHERE table_schema = 'fcon' AND table_name = %s AND column_name = %s",
        (table, name),
    ).fetchone()


def test_a_secret_keeps_the_fingerprint_of_the_addresses_it_was_saved_under_or_none(connection: Connection):
    assert column(connection, "connection_secret", "addresses_fingerprint") == ("text", "YES", None)


def test_a_task_has_not_used_its_free_rerun_until_it_does(connection: Connection):
    assert column(connection, "task", "sign_in_rerun_used") == ("boolean", "NO", "false")


def test_a_delivery_attempt_counts_as_a_try_unless_it_says_not(connection: Connection):
    assert column(connection, "delivery_attempt", "is_chargeable") == ("boolean", "NO", "true")
