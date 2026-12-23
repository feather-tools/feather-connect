"""The flows as the Flows pages show them (packages-flows-workers-pages; `catalog.flows`).

Every flow the code declares now with its settings in force and their sources, who set one by
name, and its last run; for an operator or above, and none of another tenant.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

import pytest

from fcon_server.catalog.definitions import read_definitions
from fcon_server.catalog.flows import ShownFlow, list_flows, show_flow
from fcon_server.catalog.operator_settings import Layer, set_setting
from fcon_server.catalog.recording import record
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.store.context import Context
from fcon_server.store.errors import NotFoundError
from fcon_server.store.transaction import Store
from fcon_server.users.accounts import NewUser, add_user
from fcon_server.users.rights import Caller, NotAllowedError, Role

pytestmark = pytest.mark.database

DAILY, HOURLY = "shop-flows.daily", "shop-flows.hourly"


@dataclass(frozen=True)
class _Id:
    id: UUID


@pytest.fixture
def recorded(store: Store, tenant: Context) -> Context:
    """A tenant where shop-flows 1.0 has been recorded, `daily` with a schedule in the code."""
    data: dict[str, Any] = {
        "package": "shop-flows",
        "version": "1.0",
        "flows": [{"name": HOURLY}, {"name": DAILY, "settings": {"schedule": "every 15m"}}],
        "datasets": [{"name": "shop-flows.orders", "key": ["id"]}],
    }
    record(store, Caller(tenant, Role.DEVELOPER), read_definitions(data))
    return tenant


def operator(context: Context) -> Caller:
    return Caller(context, Role.OPERATOR)


def _summary(flow: ShownFlow) -> tuple[str, str, bool, str, Layer]:
    schedule = flow.setting("schedule")
    return flow.entry.name, flow.entry.version, flow.is_on, schedule.value, schedule.layer


def test_the_flows_are_listed_by_name_with_their_settings_in_force(store: Store, recorded: Context):
    set_setting(store, operator(recorded), HOURLY, "schedule", "every 1h", protected=False)
    set_setting(store, operator(recorded), HOURLY, "on", "on", protected=False)

    shown = list_flows(store, operator(recorded))

    assert [_summary(each) for each in shown] == [
        (DAILY, "1.0", False, "every 15m", Layer.CODE),
        (HOURLY, "1.0", True, "every 1h", Layer.OPERATOR),
    ]


def test_a_flow_s_last_run_is_its_newest(store: Store, recorded: Context):
    before = list_flows(store, operator(recorded))
    entry = "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND name = %(name)s"
    for key in ("a", "b"):
        with store.transaction(recorded) as tx:
            found = tx.fetch_one(_Id, entry, {"name": DAILY})
            assert found is not None
            newest = add_run(tx, NewRun(found.id, "hand", start_key=key))

    after = list_flows(store, operator(recorded))

    assert [each.last_run for each in before] == [None, None]
    assert after[0].last_run is not None and (after[0].last_run.id, after[0].last_run.state) == (newest, "queued")
    assert after[1].last_run is None


def test_who_set_a_value_shows_by_name(store: Store, recorded: Context):
    olive = add_user(store, Caller(recorded, Role.ADMINISTRATOR), NewUser("olive", "blue-harbour-lamp", Role.OPERATOR))
    set_setting(
        store, operator(replace(recorded, actor=f"user:{olive.id}")), DAILY, "schedule", "every 1h", protected=False
    )

    schedule = show_flow(store, operator(recorded), DAILY).setting("schedule")

    assert schedule.changed_by == "olive"
    assert schedule.below is not None and (schedule.below.value, schedule.below.layer) == ("every 15m", Layer.CODE)


@pytest.mark.parametrize("name", ["shop-flows.nope", "shop-flows.orders"], ids=["unknown", "a-dataset"])
def test_what_is_no_flow_of_the_code_is_not_found(store: Store, recorded: Context, name: str):
    with pytest.raises(NotFoundError):
        show_flow(store, operator(recorded), name)


def test_another_tenant_s_flows_are_not_listed(store: Store, recorded: Context, new_tenant: Callable[[], Context]):
    assert list_flows(store, operator(new_tenant())) == []


def test_a_viewer_may_not_see_the_flows(store: Store, recorded: Context):
    with pytest.raises(NotAllowedError):
        list_flows(store, Caller(recorded, Role.VIEWER))
