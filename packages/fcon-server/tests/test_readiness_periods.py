"""An operator lists a flow's readiness periods and closes one (events-and-readiness, design decision 8; R8.4).

A close makes the period's row when there is none, else updates it, with its audit record and
reason; it is refused for a flow that does not wait, a time that is not a period's start, and a
split value the flow does not take or lacks. Another tenant's periods are never seen.
"""

import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from fcon_server.events.periods import (
    NoSuchFlowError,
    NotAPeriodStartError,
    NotWaitingError,
    close_period,
    flow_periods,
)
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.tables import CATALOG_DEFINITION, CATALOG_ENTRY, PACKAGE_VERSION
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

DAY = datetime(2026, 12, 7, tzinfo=UTC)
REASON = "shop closed for the holiday"


def a_flow(store: Store, context: Context, ready: dict[str, Any] | None) -> str:
    """A flow of a package of its own, waiting with `ready` (none: on no schedule); gives its full name."""
    package = f"shop-{secrets.token_hex(3)}"
    name = f"{package}.report"
    with store.transaction(context) as tx:
        version = tx.insert(PACKAGE_VERSION, {"package": package, "version": "1.0", "checksum": "0" * 64})
        values = {"kind": "flow", "name": name, "package": package, "package_version_id": version["id"]}
        flow = tx.insert(CATALOG_ENTRY, values | {"is_in_code": True})
        definition = {"name": name, "dataset": "elsewhere.orders"} | ({} if ready is None else {"ready": ready})
        entry = {"package_version_id": version["id"], "entry_id": flow["id"], "name": name}
        tx.insert(CATALOG_DEFINITION, entry | {"definition": Jsonb(definition)})
    return name


def ready(**more: object) -> dict[str, object]:
    datasets = [{"dataset": "elsewhere.orders", "route": None}]
    return {"datasets": datasets, "period": "day", "time_zone": "UTC", "split": None, "quiet": None} | more


@pytest.fixture
def daily(store: Store, tenant: Context) -> str:
    return a_flow(store, tenant, ready())


def closing(context: Context) -> Context:
    return Context(context.tenant_id, "system:cli", "test-close", reason=REASON)


@dataclass(frozen=True)
class Audited:
    action: str
    created_by: str
    reason: str | None
    after: dict[str, Any]


def audits(store: Store, context: Context) -> list[Audited]:
    with store.transaction(context) as tx:
        return tx.fetch_all(
            Audited,
            "SELECT action, created_by, reason, after FROM fcon.audit WHERE tenant_id = %(tenant_id)s"
            " AND table_name = 'fcon.readiness_period' ORDER BY created_at, id",
        )


def test_a_flow_with_no_period_yet_lists_none(store: Store, tenant: Context, daily: str):
    assert flow_periods(store, tenant, daily) == []


def test_closing_a_period_with_no_row_makes_it_closed(store: Store, tenant: Context, daily: str):
    close_period(store, closing(tenant), daily, "2026-12-07", None)

    [period] = flow_periods(store, tenant, daily)
    assert (period.starts_at, period.split_value, period.state, period.is_closed) == (DAY, "", "waiting", True)


def test_a_close_is_audited_with_who_and_why(store: Store, tenant: Context, daily: str):
    close_period(store, closing(tenant), daily, "2026-12-07", None)

    [audit] = audits(store, tenant)
    assert (audit.action, audit.created_by, audit.reason, audit.after["is_closed"]) == (
        "insert",
        "system:cli",
        REASON,
        True,
    )


def test_closing_a_period_the_check_made_updates_it(store: Store, tenant: Context, daily: str):
    close_period(store, closing(tenant), daily, "2026-12-07T00:00:00+00:00", None)
    with store.transaction(tenant) as tx:
        tx.execute("UPDATE fcon.readiness_period SET is_closed = false WHERE tenant_id = %(tenant_id)s")

    closed = close_period(store, closing(tenant), daily, "2026-12-07", None)

    assert (closed, [each.action for each in audits(store, tenant)]) == (True, ["insert", "update"])


def _wait_for_a_lock_wait(database_url: str) -> None:
    """Returns once some statement of the database waits on a lock; fails after 10 s."""
    deadline = time.monotonic() + 10
    with psycopg.connect(database_url, autocommit=True) as watch:
        while time.monotonic() < deadline:
            row = watch.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
            ).fetchone()
            if row is not None and row[0] > 0:
                return
            time.sleep(0.01)
    pytest.fail("no statement waited on a lock within 10 s")


def test_closing_a_period_the_check_makes_meanwhile_closes_it(
    store: Store, tenant: Context, daily: str, database_url: str
):
    """The check's insert commits after the close found no row (adversarial A18)."""
    outcome: list[BaseException | bool] = []

    def close() -> None:
        try:
            outcome.append(close_period(store, closing(tenant), daily, "2026-12-07", None))
        except Exception as failed:  # noqa: BLE001  # the test reports whatever the close raised
            outcome.append(failed)

    with psycopg.connect(database_url) as check:
        check.execute(
            "INSERT INTO fcon.readiness_period (tenant_id, id, flow_id, starts_at, ends_at, state, created_at,"
            " created_by, updated_at, updated_by, row_version)"
            " SELECT tenant_id, %s, id, %s, %s, 'waiting', %s, 'system:readiness', %s, 'system:readiness', 1"
            " FROM fcon.catalog_entry WHERE tenant_id = %s AND name = %s",
            (new_id(), DAY, DAY.replace(day=8), DAY, DAY, tenant.tenant_id, daily),
        )
        closing_thread = threading.Thread(target=close)
        closing_thread.start()
        _wait_for_a_lock_wait(database_url)
        check.commit()
    closing_thread.join(timeout=10)

    [period] = flow_periods(store, tenant, daily)
    assert (outcome, period.is_closed) == ([True], True)


def test_closing_a_closed_period_changes_nothing(store: Store, tenant: Context, daily: str):
    close_period(store, closing(tenant), daily, "2026-12-07", None)

    closed = close_period(store, closing(tenant), daily, "2026-12-07", None)

    assert (closed, len(audits(store, tenant))) == (False, 1)


def test_a_period_of_a_split_flow_is_closed_for_its_value(store: Store, tenant: Context):
    name = a_flow(store, tenant, ready(split="shop"))

    close_period(store, closing(tenant), name, "2026-12-07", "13")

    assert [each.split_value for each in flow_periods(store, tenant, name)] == ["13"]


def test_a_day_is_the_start_of_its_period_in_the_flows_time_zone(store: Store, tenant: Context):
    name = a_flow(store, tenant, ready(time_zone="Europe/Berlin"))

    close_period(store, closing(tenant), name, "2026-12-07", None)

    assert [each.starts_at for each in flow_periods(store, tenant, name)] == [datetime(2026, 12, 6, 23, tzinfo=UTC)]


def test_an_hour_without_an_offset_is_in_the_flows_time_zone(store: Store, tenant: Context):
    name = a_flow(store, tenant, ready(period="hour", time_zone="Europe/Berlin"))

    close_period(store, closing(tenant), name, "2026-12-07T10:00", None)

    assert [each.starts_at for each in flow_periods(store, tenant, name)] == [datetime(2026, 12, 7, 9, tzinfo=UTC)]


@pytest.mark.parametrize(
    ("starts", "split", "ready_with"),
    [
        ("2026-12-07T10:00:00+00:00", None, {}),
        ("the seventh", None, {}),
        ("2026-12-07", "13", {}),
        ("2026-12-07", None, {"split": "shop"}),
    ],
    ids=["not-a-period-start", "not-a-time", "split-not-taken", "split-missing"],
)
def test_a_close_that_names_no_period_of_the_flow_is_refused(
    store: Store, tenant: Context, starts: str, split: str | None, ready_with: dict[str, object]
):
    name = a_flow(store, tenant, ready(**ready_with))

    with pytest.raises(NotAPeriodStartError):
        close_period(store, closing(tenant), name, starts, split)


def test_a_flow_not_in_the_code_has_no_periods(store: Store, tenant: Context):
    with pytest.raises(NoSuchFlowError):
        flow_periods(store, tenant, "nowhere.report")


def test_a_flow_that_does_not_wait_has_no_periods(store: Store, tenant: Context):
    name = a_flow(store, tenant, None)

    with pytest.raises(NotWaitingError):
        close_period(store, closing(tenant), name, "2026-12-07", None)


def test_another_tenants_periods_are_never_listed(
    store: Store, tenant: Context, new_tenant: Callable[[], Context], daily: str
):
    other = new_tenant()
    theirs = a_flow(store, other, ready())
    with store.transaction(other) as tx:
        tx.execute(
            "UPDATE fcon.catalog_entry SET name = %(daily)s WHERE tenant_id = %(tenant_id)s AND name = %(theirs)s",
            {"daily": daily, "theirs": theirs},
        )
    close_period(store, closing(other), daily, "2026-12-07", None)

    assert (flow_periods(store, tenant, daily), len(flow_periods(store, other, daily))) == ([], 1)
