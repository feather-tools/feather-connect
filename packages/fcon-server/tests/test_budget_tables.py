"""The call budgets' tables and column, as the migration makes them (call-budgets design decisions 2, 3 and 8).

`fcon.budget` holds an operator's limits, one row per tenant and budget name, each limit optional
and above zero, the reserved share 0 to 90; `fcon.budget_window` one row per tenant, budget and
window length, its calls never below zero; `fcon.task.waits_for_budget` names the budget a task
waits for, kept in step with its waiting reason by the code, not by a check, so the previous
release's wake and cancel still write. Each test writes raw rows in a transaction it rolls back.
"""

from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID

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


@pytest.fixture
def connection(database_url: str) -> Iterator[Connection]:
    with psycopg.connect(database_url) as connection:
        yield connection
        connection.rollback()


def add_row(database: Connection, table: str, row: dict[str, object]) -> None:
    """A raw row of `fcon.<table>`, the stamps added."""
    row = {**row, **STAMPS}
    database.execute(
        sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
            sql.Identifier("fcon", table),
            sql.SQL(", ").join(sql.Identifier(column) for column in row),
            sql.SQL(", ").join(sql.Placeholder(column) for column in row),
        ),
        row,
    )


def add_budget(database: Connection, tenant: Context, **values: object) -> None:
    """A row of `fcon.budget` for shop-api, with `values` in place of its own."""
    add_row(database, "budget", {"tenant_id": tenant.tenant_id, "id": new_id(), "name": "shop-api", **values})


def add_window(database: Connection, tenant: Context, **values: object) -> None:
    """A row of `fcon.budget_window`, shop-api's day, with `values` in place of its own."""
    row = {"tenant_id": tenant.tenant_id, "id": new_id(), "budget": "shop-api", "length": "day", "window_start": AT}
    add_row(database, "budget_window", row | values)


def test_a_budget_starts_with_no_limits_and_nothing_reserved(connection: Connection, tenant: Context):
    add_budget(connection, tenant)

    row = connection.execute(
        "SELECT per_second, per_minute, per_hour, per_day, reserved_percent FROM fcon.budget WHERE tenant_id = %s",
        (tenant.tenant_id,),
    ).fetchone()

    assert row == (None, None, None, None, 0)


def test_a_budget_name_has_one_row_per_tenant(connection: Connection, tenant: Context):
    add_budget(connection, tenant)

    with pytest.raises(errors.UniqueViolation):
        add_budget(connection, tenant)


@pytest.mark.parametrize("name", ["Shop-api", "1shop", "shop api", "a" * 65, ""])
def test_a_budget_name_follows_the_name_rule(connection: Connection, tenant: Context, name: str):
    with pytest.raises(errors.CheckViolation):
        add_budget(connection, tenant, name=name)


@pytest.mark.parametrize("limit", ["per_second", "per_minute", "per_hour", "per_day"])
def test_a_limit_is_above_zero(connection: Connection, tenant: Context, limit: str):
    with pytest.raises(errors.CheckViolation):
        add_budget(connection, tenant, **{limit: 0})


@pytest.mark.parametrize("reserved", [-1, 91])
def test_the_reserved_share_is_0_to_90_percent(connection: Connection, tenant: Context, reserved: int):
    with pytest.raises(errors.CheckViolation):
        add_budget(connection, tenant, reserved_percent=reserved)


def test_a_window_starts_with_no_calls_used(connection: Connection, tenant: Context):
    add_window(connection, tenant)

    row = connection.execute("SELECT used FROM fcon.budget_window WHERE tenant_id = %s", (tenant.tenant_id,)).fetchone()

    assert row == (0,)


def test_a_budget_has_one_window_of_each_length(connection: Connection, tenant: Context):
    add_window(connection, tenant)

    with pytest.raises(errors.UniqueViolation):
        add_window(connection, tenant)


def test_a_window_length_is_a_second_a_minute_an_hour_or_a_day(connection: Connection, tenant: Context):
    with pytest.raises(errors.CheckViolation):
        add_window(connection, tenant, length="week")


def test_a_windows_calls_are_never_below_zero(connection: Connection, tenant: Context):
    with pytest.raises(errors.CheckViolation):
        add_window(connection, tenant, used=-1)


def add_task(database: Connection, tenant: Context, flow_id: UUID, **values: object) -> None:
    """A raw plan task of a run of its own of the flow, with `values` in place of its own."""
    run_id = new_id()
    run: dict[str, object] = {"tenant_id": tenant.tenant_id, "id": run_id, "flow_id": flow_id, "started_by": "hand"}
    add_row(
        database,
        "run",
        run | {"state": "running", "start_key": "budget-test"},
    )
    add_row(
        database,
        "task",
        {"tenant_id": tenant.tenant_id, "id": new_id(), "kind": "plan", "state": "queued", "run_id": run_id}
        | {"flow_id": flow_id, "package_version": "1.0", "priority": "normal"}
        | values,
    )


def test_a_task_waiting_for_a_budget_names_it(connection: Connection, tenant: Context, flow_id: UUID):
    add_task(connection, tenant, flow_id, state="waiting", waiting_reason="budget", waits_for_budget="shop-api")

    row = connection.execute(
        "SELECT waits_for_budget FROM fcon.task WHERE tenant_id = %s", (tenant.tenant_id,)
    ).fetchone()

    assert row == ("shop-api",)


def test_the_previous_release_may_park_a_task_it_woke_from_a_budget_wait_for_another_reason(
    connection: Connection, tenant: Context, flow_id: UUID
):
    add_task(connection, tenant, flow_id, state="waiting", waiting_reason="budget", waits_for_budget="shop-api")
    # As the previous release writes them, knowing no budget (convention 15): woken, then waiting for its hours.
    connection.execute(
        "UPDATE fcon.task SET state = 'queued', waiting_reason = NULL WHERE tenant_id = %s", (tenant.tenant_id,)
    )

    connection.execute(
        "UPDATE fcon.task SET state = 'waiting', waiting_reason = 'hours' WHERE tenant_id = %s", (tenant.tenant_id,)
    )

    row = connection.execute(
        "SELECT waiting_reason FROM fcon.task WHERE tenant_id = %s", (tenant.tenant_id,)
    ).fetchone()
    assert row == ("hours",)
