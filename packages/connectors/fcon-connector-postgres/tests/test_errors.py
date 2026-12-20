"""What Postgres said, passed on as `Retry`, `Fail` or a refused row's reason, never with a row's values (design 3).

Spec: postgres-connector, "A table a side may not use is named"; Threats (credentials, no values).
"""

import psycopg
import pytest
from psycopg import errors, sql

from fcon_connector_postgres import PostgresSettings
from fcon_connector_postgres.connecting import identifier
from fcon_connector_postgres.errors import Where, mapped, message
from fcon_sdk.changes import Fail, Retry

from .conftest import Shop


def _side() -> PostgresSettings:
    resolved = PostgresSettings.resolve(
        environment={"host": "db.example.test", "database": "shop", "user": "writer"}, secrets={"password": "p"}
    ).values
    assert isinstance(resolved, PostgresSettings)
    return resolved


WRITING = Where("write", _side(), "order_copy", key="order_id")


@pytest.mark.parametrize(
    "error",
    [
        errors.SerializationFailure,
        errors.DeadlockDetected,
        errors.AdminShutdown,
        errors.QueryCanceled,
        errors.LockNotAvailable,
        errors.ConnectionFailure,
    ],
)
def test_a_passing_problem_is_tried_again(error: type[psycopg.Error]):
    assert isinstance(mapped(error("it passes"), WRITING), Retry)


def test_a_connection_lost_mid_call_is_tried_again():
    lost = psycopg.OperationalError("consuming input failed: server closed the connection unexpectedly")

    assert mapped(lost, WRITING).reason == (
        "the database at db.example.test:5432 could not be reached: server closed the connection unexpectedly"
    )


def test_a_certificate_that_cannot_be_checked_is_a_tls_problem():
    unchecked = psycopg.OperationalError(
        'connection to server at "db.example.test" (10.0.0.5), port 5432 failed: SSL error: certificate verify failed'
    )

    assert mapped(unchecked, WRITING).reason == (
        "the database's certificate could not be checked: SSL error: certificate verify failed"
    )


def test_a_table_the_write_side_may_not_write_is_named():
    refused = mapped(errors.InsufficientPrivilege("permission denied for table order_copy"), WRITING)

    assert (type(refused), refused.reason) == (Fail, "the write side may not write the table order_copy")


def test_a_record_of_changes_the_write_side_may_not_write_is_named():
    refused = mapped(errors.InsufficientPrivilege("permission denied for table fcon_change"), WRITING)

    assert refused.reason == "the write side may not write the record of changes public.fcon_change"


def test_a_key_without_a_unique_index_says_it_needs_one():
    refused = mapped(errors.InvalidColumnReference("there is no unique or exclusion constraint"), WRITING)

    assert (type(refused), refused.reason) == (
        Fail,
        "the table order_copy needs a unique index on its key order_id: the upsert writes by it",
    )


def test_an_error_psycopg_meets_itself_fails_the_call():
    refused = mapped(psycopg.ProgrammingError("cannot adapt type 'set'"), Where("read", _side(), None))

    assert (type(refused), refused.reason) == (Fail, "the query: cannot adapt type 'set'")


@pytest.mark.database
def test_a_data_error_leaves_out_the_value_it_quotes(shop: Shop):
    with psycopg.connect(shop.url) as connection, pytest.raises(psycopg.DataError) as refused:
        connection.execute("SELECT 'a-secret-value'::int")

    assert message(refused.value) == 'invalid input syntax for type integer: "…"'


@pytest.mark.database
def test_a_data_error_masks_a_value_it_quotes_inside_its_message(shop: Shop):
    with psycopg.connect(shop.url) as connection, pytest.raises(psycopg.DataError) as refused:
        connection.execute("SELECT '99999999999'::int")

    assert message(refused.value) == 'value "…" is out of range for type integer'


@pytest.mark.database
def test_a_refused_row_names_its_constraint_without_the_detail_line(shop: Shop):
    shop.execute("CREATE TABLE orders (order_id int, total numeric CONSTRAINT total_is_positive CHECK (total > 0))")

    with psycopg.connect(shop.url) as connection, pytest.raises(psycopg.IntegrityError) as refused:
        connection.execute(sql.SQL("INSERT INTO {} VALUES (1002, -5)").format(identifier(shop.table("orders"))))

    assert message(refused.value) == 'new row for relation "orders" violates check constraint "total_is_positive"'


@pytest.mark.database
def test_a_data_error_masks_a_value_holding_a_double_quote_whole(shop: Shop):
    with psycopg.connect(shop.url) as connection, pytest.raises(psycopg.DataError) as refused:
        connection.execute("""SELECT 'ab"secret-part'::int""")

    assert message(refused.value) == 'invalid input syntax for type integer: "…"'
