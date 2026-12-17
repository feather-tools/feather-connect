"""A route's starting point: the snapshot as of the dataset's last commit (design decision 6, ADR 0034, eight rounds).

Added by the catalog or switched on again by an operator, a route gets a `starting` delivery of
each slice's state as of the dataset's last commit; a seal racing the start misses no commit and
sends none twice.
"""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

import psycopg
import pytest
from server_kit import DATASET_DEFINITION, Ledger, a_catalog, an_order

from fcon_server.catalog import operator_settings
from fcon_server.catalog.definitions import read_definitions
from fcon_server.catalog.recording import record
from fcon_server.delivery import starting
from fcon_server.store.context import Context
from fcon_server.store.tables import HOLD, WAITING_RECORD
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.rights import Caller, Role

pytestmark = pytest.mark.database

type SetSetting = Callable[[Context, UUID, str, str], None]


@dataclass(frozen=True)
class Shown:
    id: UUID
    partition_id: UUID
    kind: str
    content: str
    state: str
    commit_number: int
    reason: str | None
    pin_id: UUID | None


def shown(route: Ledger) -> list[Shown]:
    return route.run(
        lambda tx: tx.fetch_all(
            Shown,
            "SELECT id, partition_id, kind, content, state, commit_number, reason, pin_id FROM fcon.delivery"
            " WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s ORDER BY commit_number, id",
            {"route_id": route.route_id},
        )
    )


@dataclass(frozen=True)
class Start:
    as_of_commit: int
    reason: str


def starts(route: Ledger) -> list[tuple[int, str]]:
    found = route.run(
        lambda tx: tx.fetch_all(
            Start,
            "SELECT as_of_commit, reason FROM fcon.route_start WHERE tenant_id = %(tenant_id)s"
            " AND route_id = %(route_id)s ORDER BY created_at, id",
            {"route_id": route.route_id},
        )
    )
    return [(start.as_of_commit, start.reason) for start in found]


@pytest.fixture
def switched_off(store: Store, tenant: Context, set_setting: SetSetting) -> Ledger:
    """A route switched off, so its dataset's seals make it nothing."""
    dataset_id, routes = a_catalog(store, tenant, {"warehouse": {}})
    set_setting(tenant, routes["warehouse"], "on", "off")
    return Ledger(store, tenant, dataset_id, routes["warehouse"])


def switch_on(route: Ledger) -> None:
    name = route.run(lambda tx: _name(tx, route.route_id))
    operator_settings.set_setting(route.store, Caller(route.tenant, Role.OPERATOR), name, "on", "on", protected=False)


@dataclass(frozen=True)
class _Named:
    name: str


def _name(tx: Transaction, route_id: UUID) -> str:
    found = tx.fetch_one(
        _Named, "SELECT name FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(id)s", {"id": route_id}
    )
    assert found is not None
    return found.name


def test_a_route_started_gets_each_slices_state_at_the_last_commit(warehouse: Ledger):
    warehouse.seal(an_order(1001))
    warehouse.seal(an_order(1002, day="2026-10-19"))

    commit = warehouse.run(lambda tx: starting.start_route(tx, warehouse.route_id, "added"))

    made = [row for row in shown(warehouse) if row.kind == "starting"]
    assert commit == 2
    assert [(row.content, row.state, row.commit_number, row.pin_id is not None) for row in made] == [
        ("state", "waiting", 2, True),
        ("state", "waiting", 2, True),
    ]
    assert starts(warehouse) == [(2, "added")]


def test_a_slice_whose_versions_all_expired_still_gets_its_state(switched_off: Ledger):
    """Retention expired the slice's versions; its snapshot base still holds the records."""
    switched_off.read_in(an_order(1001))
    switched_off.run(
        lambda tx: tx.execute(
            "UPDATE fcon.version SET state = 'expired' WHERE tenant_id = %(tenant_id)s AND dataset_id = %(id)s",
            {"id": switched_off.dataset_id},
        )
    )

    switch_on(switched_off)

    assert [(row.kind, row.commit_number) for row in shown(switched_off)] == [("starting", 1)]


def test_a_route_switched_off_starts_nothing(switched_off: Ledger):
    switched_off.read_in(an_order(1001))

    assert switched_off.run(lambda tx: starting.start_route(tx, switched_off.route_id, "added")) is None
    assert (shown(switched_off), starts(switched_off)) == ([], [])


def test_a_route_started_twice_at_one_commit_reuses_its_open_start(warehouse: Ledger):
    warehouse.seal(an_order(1001))
    warehouse.move(warehouse.deliveries()[0], "skipped")
    warehouse.run(lambda tx: starting.start_route(tx, warehouse.route_id, "added"))

    warehouse.run(lambda tx: starting.start_route(tx, warehouse.route_id, "added"))

    assert ([row.kind for row in shown(warehouse)].count("starting"), len(starts(warehouse))) == (1, 2)


def test_a_route_needing_approval_starts_held(warehouse: Ledger, set_setting: SetSetting):
    warehouse.seal(an_order(1001))
    set_setting(warehouse.tenant, warehouse.route_id, "approval", "always")

    warehouse.run(lambda tx: starting.start_route(tx, warehouse.route_id, "added"))

    assert [row.state for row in shown(warehouse) if row.kind == "starting"] == ["held"]


def test_a_restart_skips_the_routes_open_deliveries(warehouse: Ledger):
    old = warehouse.seal(an_order(1001))

    warehouse.run(lambda tx: starting.start_route(tx, warehouse.route_id, "restarted"))

    skipped = next(row for row in shown(warehouse) if row.id == old)
    assert (skipped.state, skipped.reason) == ("skipped", "restarted from the current state")


@dataclass(frozen=True)
class State:
    state: str


def test_a_restart_withdraws_the_routes_holds_and_replaces_its_waiting_records(warehouse: Ledger):
    old = warehouse.seal(an_order(1001))
    warehouse.started(old)

    def records_held(tx: Transaction) -> None:
        values = {"route_id": warehouse.route_id, "delivery_id": old}
        hold = tx.insert(HOLD, {**values, "kind": "records", "dataset_id": warehouse.dataset_id, "state": "waiting"})
        waiting = {"block_number": 1, "row_index": 0, "key": "1001", "waits_for": "approval", "state": "waiting"}
        tx.insert(WAITING_RECORD, {**values, **waiting, "hold_id": hold["id"]})

    warehouse.run(records_held)

    warehouse.run(lambda tx: starting.start_route(tx, warehouse.route_id, "restarted"))

    holds = warehouse.run(
        lambda tx: tx.fetch_all(
            State,
            "SELECT state FROM fcon.hold WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s",
            {"route_id": warehouse.route_id},
        )
    )
    waiting = warehouse.run(
        lambda tx: tx.fetch_all(
            State,
            "SELECT state FROM fcon.waiting_record WHERE tenant_id = %(tenant_id)s AND route_id = %(route_id)s",
            {"route_id": warehouse.route_id},
        )
    )
    assert (holds, waiting) == ([State("withdrawn")], [State("replaced")])


def test_a_route_switched_on_again_restarts_from_the_current_state(switched_off: Ledger):
    switched_off.read_in(an_order(1001))

    switch_on(switched_off)

    assert ([(row.kind, row.commit_number) for row in shown(switched_off)], starts(switched_off)) == (
        [("starting", 1)],
        [(1, "restarted")],
    )


def test_a_route_whose_operators_off_is_cleared_restarts(switched_off: Ledger):
    switched_off.read_in(an_order(1001))
    name = switched_off.run(lambda tx: _name(tx, switched_off.route_id))

    operator_settings.clear_setting(
        switched_off.store, Caller(switched_off.tenant, Role.OPERATOR), name, "on", protected=False
    )

    assert starts(switched_off) == [(1, "restarted")]


def test_a_route_switched_on_when_on_already_does_not_restart(warehouse: Ledger):
    warehouse.read_in(an_order(1001))

    switch_on(warehouse)

    assert starts(warehouse) == []


def test_a_route_the_catalog_records_for_a_live_dataset_starts_from_its_state(store: Store, tenant: Context):
    package = "shop-starts"
    dataset = f"{package}.orders"
    developer = Caller(tenant, Role.DEVELOPER)
    datasets = [{"name": dataset, **DATASET_DEFINITION}]
    record(store, developer, read_definitions({"package": package, "version": "1.0", "datasets": datasets}))
    dataset_id = _entry(store, tenant, dataset)
    Ledger(store, tenant, dataset_id, dataset_id).read_in(an_order(1001))
    routes = [{"name": f"{package}.warehouse", "flow": f"{package}.copy", "dataset": dataset}]
    flows: list[dict[str, object]] = [
        {"name": f"{package}.copy", "dataset": dataset, "routes": [f"{package}.warehouse"], "settings": {}}
    ]

    record(
        store,
        developer,
        read_definitions(
            {"package": package, "version": "1.1", "datasets": datasets, "flows": flows, "routes": routes}
        ),
    )

    warehouse = Ledger(store, tenant, dataset_id, _entry(store, tenant, f"{package}.warehouse"))
    assert ([(row.kind, row.commit_number) for row in shown(warehouse)], starts(warehouse)) == (
        [("starting", 1)],
        [(1, "added")],
    )


def _entry(store: Store, tenant: Context, name: str) -> UUID:
    with store.transaction(tenant) as tx:
        found = tx.fetch_one(
            _Id, "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND name = %(name)s", {"name": name}
        )
    assert found is not None
    return found.id


@dataclass(frozen=True)
class _Id:
    id: UUID


def waiting_for_rows(database_url: str, count: int) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with psycopg.connect(database_url) as connection:
            row = connection.execute(b"SELECT count(*) FROM pg_locks WHERE NOT granted").fetchone()
        if row is not None and row[0] >= count:
            return
        time.sleep(0.01)
    pytest.fail("the racers never waited for the progress row")


def test_a_start_racing_a_seal_misses_no_commit_and_sends_none_twice(switched_off: Ledger, database_url: str):
    switched_off.read_in(an_order(1001))
    racers = [
        threading.Thread(target=lambda: switched_off.read_in(an_order(1001, amount="12.00"))),
        threading.Thread(target=lambda: switch_on(switched_off)),
    ]
    with psycopg.connect(database_url) as holder:
        holder.execute(
            b"SELECT 1 FROM fcon.dataset_progress WHERE tenant_id = %s AND dataset_id = %s FOR UPDATE",
            [switched_off.tenant.tenant_id, switched_off.dataset_id],
        )
        for racer in racers:
            racer.start()
        waiting_for_rows(database_url, 2)
    for racer in racers:
        racer.join()

    [(start_commit, _)] = starts(switched_off)
    live = [row.commit_number for row in shown(switched_off) if row.kind == "live"]
    assert all(commit > start_commit for commit in live)
    assert max([start_commit, *live]) == 2


def flow_to(dataset: str, package: str = "shop-moves") -> dict[str, object]:
    """The flow `<package>.copy` and its route `<package>.warehouse`, sending the package's `dataset`."""
    full = f"{package}.{dataset}"
    return {
        "flows": [{"name": f"{package}.copy", "dataset": full, "routes": [f"{package}.warehouse"], "settings": {}}],
        "routes": [{"name": f"{package}.warehouse", "flow": f"{package}.copy", "dataset": full}],
    }


def test_a_route_moved_to_another_dataset_starts_from_that_datasets_state(store: Store, tenant: Context):
    package = "shop-moves"
    developer = Caller(tenant, Role.DEVELOPER)
    datasets = [{"name": f"{package}.{name}", **DATASET_DEFINITION} for name in ("orders", "returns")]
    record(
        store,
        developer,
        read_definitions({"package": package, "version": "1.0", "datasets": datasets, **flow_to("orders")}),
    )
    returns = _entry(store, tenant, f"{package}.returns")
    Ledger(store, tenant, returns, returns).read_in(an_order(1001))

    record(
        store,
        developer,
        read_definitions({"package": package, "version": "1.1", "datasets": datasets, **flow_to("returns")}),
    )

    warehouse = Ledger(store, tenant, returns, _entry(store, tenant, f"{package}.warehouse"))
    assert starts(warehouse) == [(0, "added"), (1, "added")]


def test_a_restart_leaves_a_delivery_applied_since_it_was_listed(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    warehouse.apply(delivery_id)

    warehouse.run(lambda tx: starting._clear_old_work(tx, warehouse.route_id, [delivery_id]))  # pyright: ignore[reportPrivateUsage]

    assert warehouse.read(delivery_id).state == "applied"
