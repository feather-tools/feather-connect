"""The budget a task counts its calls against, and the priority it takes them at (call-budgets design decisions 1 and 4).

A read task, and an event seal, count against the budget its flow's dataset names; a deliver task
against the one its route names. A read or seal takes its flow's `call-priority` in force; a deliver
task its route's, else its flow's: an operator's value over the code's, over the default, normal.
A task whose work names no budget has none. Each test has a tenant and a package of its own.
"""

import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from fcon_server.budgets.tasks import BatchLimit, TaskBudget, batch_limit, task_budget
from fcon_server.budgets.windows import read_limits
from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.store.context import Context
from fcon_server.store.tables import (
    BUDGET,
    CATALOG_DEFINITION,
    CATALOG_ENTRY,
    DELIVERY,
    OPERATOR_SETTING,
    PACKAGE_VERSION,
    PARTITION,
)
from fcon_server.store.transaction import Store, Transaction

pytestmark = pytest.mark.database


def entry(tx: Transaction, version: object, kind: str, name: str, definition: Mapping[str, Any]) -> UUID:
    """Adds a catalog entry of the version and its definition; gives the entry's id."""
    found = tx.insert(
        CATALOG_ENTRY,
        {"kind": kind, "name": name, "package": name.split(".")[0], "package_version_id": version, "is_in_code": True},
    )
    tx.insert(
        CATALOG_DEFINITION,
        {"package_version_id": version, "entry_id": found["id"], "name": name, "definition": Jsonb(definition)},
    )
    return UUID(str(found["id"]))


STARTING: dict[str, object] = {"commit_number": 1, "kind": "starting", "content": "state", "state": "waiting"}


class Shop:
    """A package of its own: a dataset `orders`, its flow `copy` and the flow's route `stock`, with the items given."""

    def __init__(
        self,
        store: Store,
        tenant: Context,
        *,
        dataset: Mapping[str, Any] | None = None,
        flow: Mapping[str, Any] | None = None,
        route: Mapping[str, Any] | None = None,
    ) -> None:
        self.store, self.tenant = store, tenant
        package = f"shop-{secrets.token_hex(3)}"
        names = {"dataset": f"{package}.orders", "flow": f"{package}.copy", "route": f"{package}.stock"}
        with store.transaction(tenant) as tx:
            version = tx.insert(PACKAGE_VERSION, {"package": package, "version": "1.0", "checksum": "0" * 64})["id"]
            self.dataset_id = entry(
                tx, version, "dataset", names["dataset"], {"name": names["dataset"], **(dataset or {})}
            )
            self.flow_id = entry(
                tx, version, "flow", names["flow"], {"name": names["flow"], "dataset": names["dataset"], **(flow or {})}
            )
            self.route_id = entry(
                tx,
                version,
                "route",
                names["route"],
                {"name": names["route"], "flow": names["flow"], "dataset": names["dataset"], **(route or {})},
            )

    def operator_sets(self, entry_id: UUID, setting: str, value: str) -> None:
        with self.store.transaction(self.tenant) as tx:
            tx.insert(OPERATOR_SETTING, {"entry_id": entry_id, "setting": setting, "value": value})

    def task(self, kind: str, *, is_hosted: bool = False) -> UUID:
        """Adds a task of `kind` of the flow: a deliver task naming a delivery of the route, any other of a run of its own."""
        with self.store.transaction(self.tenant) as tx:
            partition = tx.insert(PARTITION, {"dataset_id": self.dataset_id, "values": Jsonb({}), "values_key": "{}"})
            if kind == "deliver":
                delivery = tx.insert(
                    DELIVERY,
                    {"route_id": self.route_id, "dataset_id": self.dataset_id, "partition_id": partition["id"]}
                    | STARTING,
                )
                new = NewTask("deliver", self.flow_id, "1.0", delivery_id=UUID(str(delivery["id"])))
            else:
                run_id = add_run(tx, NewRun(self.flow_id, "hand", start_key=secrets.token_hex(4)))
                partition_id = UUID(str(partition["id"])) if kind == "seal" else None
                new = NewTask(kind, self.flow_id, "1.0", run_id=run_id, partition_id=partition_id, is_hosted=is_hosted)  # pyright: ignore[reportArgumentType]
            task_id = add_task(tx, new)
        assert task_id is not None
        return task_id

    def goes_live_without_budgets(self) -> None:
        """Version 2.0 of the package goes live: the same entries, naming no budget."""
        with self.store.transaction(self.tenant) as tx:
            package = tx.fetch_one(
                _Package,
                "SELECT package FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
                {"id": self.flow_id},
            )
            assert package is not None
            version = tx.insert(PACKAGE_VERSION, {"package": package.package, "version": "2.0", "checksum": "1" * 64})[
                "id"
            ]
            for entry_id in (self.dataset_id, self.flow_id, self.route_id):
                tx.insert(
                    CATALOG_DEFINITION,
                    {
                        "package_version_id": version,
                        "entry_id": entry_id,
                        "name": "same",
                        "definition": Jsonb({"name": "same"}),
                    },
                )
                tx.execute(
                    "UPDATE fcon.catalog_entry SET package_version_id = %(version)s WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
                    {"version": version, "id": entry_id},
                )

    def budget_of(self, task_id: UUID) -> TaskBudget | None:
        with self.store.transaction(self.tenant) as tx:
            return task_budget(tx, task_id)


# -- the budget -------------------------------------------------------------------


def test_a_read_counts_against_its_datasets_budget(store: Store, tenant: Context):
    shop = Shop(store, tenant, dataset={"budget": "shop-api"})

    assert shop.budget_of(shop.task("read")) == TaskBudget("shop-api", "normal")


def test_an_event_seal_counts_against_its_datasets_budget(store: Store, tenant: Context):
    shop = Shop(store, tenant, dataset={"budget": "shop-api"})

    assert shop.budget_of(shop.task("seal", is_hosted=True)) == TaskBudget("shop-api", "normal")


def test_a_batch_seal_makes_no_call_and_has_no_budget(store: Store, tenant: Context):
    shop = Shop(store, tenant, dataset={"budget": "shop-api"})

    assert shop.budget_of(shop.task("seal")) is None


def test_a_deliver_task_counts_against_its_routes_budget(store: Store, tenant: Context):
    shop = Shop(store, tenant, dataset={"budget": "shop-api"}, route={"budget": "stock-api"})

    assert shop.budget_of(shop.task("deliver")) == TaskBudget("stock-api", "normal")


def test_a_read_whose_dataset_names_no_budget_has_none(store: Store, tenant: Context):
    shop = Shop(store, tenant, route={"budget": "stock-api"})

    assert shop.budget_of(shop.task("read")) is None


def test_a_deliver_task_whose_route_names_no_budget_has_none(store: Store, tenant: Context):
    shop = Shop(store, tenant, dataset={"budget": "shop-api"})

    assert shop.budget_of(shop.task("deliver")) is None


def test_a_plan_task_has_no_budget(store: Store, tenant: Context):
    shop = Shop(store, tenant, dataset={"budget": "shop-api"})

    assert shop.budget_of(shop.task("plan")) is None


@pytest.mark.parametrize(
    ("trigger", "is_urgent"), [("manual", True), ("event", True), ("poll", False), ("comparison", False)]
)
def test_calls_of_work_a_person_or_an_event_started_are_urgent(
    store: Store, tenant: Context, force_task: Callable[..., None], trigger: str, is_urgent: bool
):
    shop = Shop(store, tenant, dataset={"budget": "shop-api"})
    task_id = shop.task("read")
    force_task(tenant, task_id, trigger=trigger)

    assert shop.budget_of(task_id) == TaskBudget("shop-api", "normal", is_urgent)


@pytest.mark.parametrize(
    ("dataset", "kept"),
    [
        ({"budget": "shop-api", "source": {"implements": ["fetch"]}}, 10),
        ({"budget": "shop-api", "source": {"implements": ["list_all"]}}, 0),
        ({"budget": "shop-api", "source": None}, 0),  # a table of slices
        ({"budget": "stock-api", "source": {"implements": ["fetch"]}}, 0),
    ],
    ids=["fetches-by-key", "cannot-fetch", "no-source-of-its-own", "another-budget"],
)
def test_a_share_is_kept_only_in_a_budget_whose_source_fetches_by_key(
    store: Store, tenant: Context, dataset: Mapping[str, Any], kept: int
):
    Shop(store, tenant, dataset=dataset)
    with store.transaction(tenant) as tx:
        tx.insert(BUDGET, {"name": "shop-api", "per_day": 100})

        assert read_limits(tx, "shop-api").kept_percent == kept


# -- the priority -----------------------------------------------------------------


def test_a_read_takes_its_flows_priority_in_the_code(store: Store, tenant: Context):
    shop = Shop(store, tenant, dataset={"budget": "shop-api"}, flow={"settings": {"call-priority": "high"}})

    assert shop.budget_of(shop.task("read")) == TaskBudget("shop-api", "high")


def test_an_operators_priority_comes_before_the_codes(store: Store, tenant: Context):
    shop = Shop(store, tenant, dataset={"budget": "shop-api"}, flow={"settings": {"call-priority": "high"}})
    shop.operator_sets(shop.flow_id, "call-priority", "normal")

    assert shop.budget_of(shop.task("read")) == TaskBudget("shop-api", "normal")


def test_a_deliver_task_takes_its_routes_priority(store: Store, tenant: Context):
    shop = Shop(
        store,
        tenant,
        flow={"settings": {"call-priority": "normal"}},
        route={"budget": "stock-api", "settings": {"call-priority": "high"}},
    )

    assert shop.budget_of(shop.task("deliver")) == TaskBudget("stock-api", "high")


def test_a_deliver_task_whose_route_has_no_priority_takes_its_flows(store: Store, tenant: Context):
    shop = Shop(store, tenant, flow={"settings": {"call-priority": "high"}}, route={"budget": "stock-api"})

    assert shop.budget_of(shop.task("deliver")) == TaskBudget("stock-api", "high")


def test_an_operators_route_priority_comes_before_its_flows(store: Store, tenant: Context):
    shop = Shop(store, tenant, flow={"settings": {"call-priority": "high"}}, route={"budget": "stock-api"})
    shop.operator_sets(shop.route_id, "call-priority", "normal")

    assert shop.budget_of(shop.task("deliver")) == TaskBudget("stock-api", "normal")


def test_a_read_leaves_its_routes_priority_aside(store: Store, tenant: Context):
    shop = Shop(store, tenant, dataset={"budget": "shop-api"}, route={"settings": {"call-priority": "high"}})

    assert shop.budget_of(shop.task("read")) == TaskBudget("shop-api", "normal")


# -- the most one batch may plan (design decision 9) ---------------------------------


def _limits(store: Store, tenant: Context, **limits: int) -> None:
    with store.transaction(tenant) as tx:
        tx.insert(BUDGET, {"name": "shop-api", **limits})


def _batch_limit(shop: Shop, task_id: UUID) -> BatchLimit | None:
    with shop.store.transaction(shop.tenant) as tx:
        return batch_limit(tx, task_id)


def test_a_tasks_batch_is_limited_to_its_budgets_smallest_window_at_its_priority(store: Store, tenant: Context):
    shop = Shop(store, tenant, route={"budget": "shop-api"})
    _limits(store, tenant, per_hour=1000, per_day=5000, reserved_percent=10)

    found = _batch_limit(shop, shop.task("deliver"))

    assert found == BatchLimit("shop-api", 900, "hour")
    assert found is not None and found.reason == "split to fit budget shop-api: 900 calls per hour"


def test_a_task_whose_budget_has_no_limits_plans_any_batch(store: Store, tenant: Context):
    shop = Shop(store, tenant, route={"budget": "shop-api"})

    assert _batch_limit(shop, shop.task("deliver")) is None


def test_a_task_whose_work_names_no_budget_plans_any_batch(store: Store, tenant: Context):
    shop = Shop(store, tenant)
    _limits(store, tenant, per_hour=10)

    assert _batch_limit(shop, shop.task("deliver")) is None


@dataclass(frozen=True)
class _Package:
    package: str


def test_a_tasks_budget_is_its_pinned_versions_not_the_live_ones(store: Store, tenant: Context):
    """Adversarial round 2, L1-4: the task runs its own version's code, so it counts against that code's budget."""
    shop = Shop(store, tenant, route={"budget": "shop-api"})
    task_id = shop.task("deliver")  # pinned at 1.0
    shop.goes_live_without_budgets()

    assert shop.budget_of(task_id) == TaskBudget("shop-api", "normal")


def test_a_reads_budget_is_found_after_a_later_version_renamed_its_dataset(store: Store, tenant: Context):
    """Adversarial round 3, L1-5: the live entry's new name is not its pinned flow's, which still names the old one."""
    shop = Shop(store, tenant, dataset={"budget": "shop-api"})
    task_id = shop.task("read")  # pinned at 1.0
    with store.transaction(tenant) as tx:
        tx.execute(
            "UPDATE fcon.catalog_entry SET name = name || '-renamed' WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": shop.dataset_id},
        )

    assert shop.budget_of(task_id) == TaskBudget("shop-api", "normal")
