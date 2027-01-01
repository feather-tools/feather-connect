"""Testing a Postgres connection: each side signs in; each operation writes the record of changes and keeps nothing.

Spec: postgres-connector, "Testing the connection checks the record of changes" and "The
connection uses TLS unless the operator turns it off"; connector-packages, the self-check.
"""

import io

import pytest

from fcon_connector_postgres import package
from fcon_connector_postgres.checks import check_sign_in, check_write
from fcon_sdk.boundary.context import Wire
from fcon_sdk.boundary.self_check import CheckLine, SideValues, check_lines
from fcon_sdk.changes import Fail

from .conftest import MakeContext, MakeRole, Shop

pytestmark = pytest.mark.database


def _side(shop: Shop, **given: str) -> SideValues:
    settings = shop.settings(**given)
    values: dict[str, object] = {
        "host": settings.host,
        "port": settings.port,
        "database": settings.database,
        "user": settings.user,
        "tls_mode": settings.tls_mode,
        "change_table": settings.change_table,
    }
    return SideValues({"environment": values}, {"password": settings.password.reveal()})


def _lines(shop: Shop, **given: str) -> list[CheckLine]:
    side = _side(shop, **given)
    return check_lines(package, {"read": side, "write": side}, Wire(io.BytesIO(), io.BytesIO()))


def test_every_operation_is_checked_without_writing(shop: Shop):
    shop.create_change_table()

    lines = _lines(shop)

    assert [(line.name, line.outcome) for line in lines] == [
        ("read", "ok"),
        ("write", "ok"),
        ("table", "not_tried"),
        ("query", "not_tried"),
        ("upsert", "ok"),
        ("replace_slice", "ok"),
        ("append", "ok"),
    ]
    assert shop.rows("SELECT * FROM fcon_change") == []


def test_a_missing_record_of_changes_is_named_in_the_test(shop: Shop):
    [upsert] = [line for line in _lines(shop) if line.name == "upsert"]

    assert (upsert.outcome, upsert.reason) == (
        "failed",
        (
            f"the record of changes {shop.table('fcon_change')} is missing: create it with the SQL in the package's "
            "README (fcon_connector_postgres/change_table.sql)"
        ),
    )


@pytest.mark.parametrize("tls_mode", ["verify-full", "require"])
def test_a_database_without_tls_fails_the_sign_in_when_tls_is_asked_for(shop: Shop, tls_mode: str):
    [read, *_] = _lines(shop, tls_mode=tls_mode)

    assert (read.outcome, read.reason) == (
        "failed",
        (
            f"the database at {shop.settings().host}:{shop.settings().port} offers no TLS, and the tls_mode {tls_mode} "
            "needs it"
        ),
    )


def test_a_database_that_cannot_be_reached_fails_the_sign_in(shop: Shop, context: MakeContext, free_port: int):
    with pytest.raises(Fail, match="could not be reached"):
        check_sign_in(context(shop.settings(host="127.0.0.1", port=str(free_port))))


def test_a_write_side_that_may_not_write_the_record_of_changes_fails_its_check(
    shop: Shop, context: MakeContext, login_role: MakeRole
):
    shop.create_change_table()
    user, password = login_role()
    shop.execute(f"GRANT SELECT ON fcon_change TO {user}")

    with pytest.raises(Fail) as refused:
        check_write(context(shop.settings(user=user, password=password)))

    assert refused.value.reason == f"the write side may not write the record of changes {shop.table('fcon_change')}"


def test_a_write_side_that_cannot_reach_the_database_fails_its_check(shop: Shop, context: MakeContext, free_port: int):
    with pytest.raises(Fail, match="could not be reached"):
        check_write(context(shop.settings(host="127.0.0.1", port=str(free_port))))
