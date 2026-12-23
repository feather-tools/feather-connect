"""Deliveries made in the seal's transaction (delivery-ledger, design decisions 1, 2, 5 and 7).

A seal makes one live delivery of each version it stored for every route of the dataset that is in
the code and on; a route that replaces whole slices gets the slice's state, and the old slice a
record moved out of; approval holds them; a complete version supersedes a failed delivery when
the route says so.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

import pytest

from fcon_sdk.core.partitions import Field, Scheme, Values
from fcon_server.data.reading import start_read
from fcon_server.data.sealing import SliceResult
from fcon_server.data.versions import Dataset
from fcon_server.delivery import ledger
from fcon_server.store.context import Context
from fcon_server.store.tables import CATALOG_ENTRY
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

type NewCatalog = Callable[[Context, Mapping[str, Mapping[str, object]]], tuple[UUID, dict[str, UUID]]]
type SetSetting = Callable[[Context, UUID, str, str], None]

BY_SHOP_AND_DAY = Scheme((Field("shop", "value", "shop"), Field("day", "day", "ordered_at")))
ON_18_OCT: Values = {"shop": 12, "day": "2026-10-18"}
ON_19_OCT: Values = {"shop": 12, "day": "2026-10-19"}


def an_order(order_id: int, day: str = "2026-10-18", amount: str = "10.00") -> dict[str, object]:
    return {"order_id": order_id, "shop": 12, "ordered_at": f"{day}T09:30:00+00:00", "amount": Decimal(amount)}


def read_once(
    store: Store, tenant: Context, dataset_id: UUID, records: list[dict[str, object]], slices: list[Values] | None
) -> list[SliceResult]:
    read = start_read(store, tenant, Dataset(dataset_id, "order_id", BY_SHOP_AND_DAY), slices)
    read.add(records)
    return read.seal()


@dataclass(frozen=True)
class Made:
    route_id: UUID
    partition_id: UUID
    version_id: UUID | None
    commit_number: int
    kind: str
    content: str
    state: str
    package_version_id: UUID | None


def deliveries(store: Store, tenant: Context, dataset_id: UUID) -> list[Made]:
    with store.transaction(tenant) as tx:
        return tx.fetch_all(
            Made,
            "SELECT route_id, partition_id, version_id, commit_number, kind, content, state, package_version_id"
            " FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s ORDER BY id",
            {"dataset_id": dataset_id},
        )


@dataclass(frozen=True)
class Id:
    id: UUID


def package_version_of(store: Store, tenant: Context, route_id: UUID) -> UUID:
    with store.transaction(tenant) as tx:
        found = tx.fetch_one(
            Id,
            "SELECT package_version_id AS id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": route_id},
        )
    assert found is not None
    return found.id


def test_a_seal_makes_a_waiting_live_delivery_of_its_version_for_each_route(
    store: Store, tenant: Context, new_catalog: NewCatalog
):
    dataset_id, routes = new_catalog(tenant, {"warehouse": {}, "ledger": {}})

    [result] = read_once(store, tenant, dataset_id, [an_order(1001)], None)

    package_version = package_version_of(store, tenant, routes["warehouse"])
    assert set(deliveries(store, tenant, dataset_id)) == {
        Made(route_id, result.partition_id, result.version_id, 1, "live", "changes", "waiting", package_version)
        for route_id in routes.values()
    }


def test_a_seal_makes_nothing_for_a_route_of_another_dataset(store: Store, tenant: Context, new_catalog: NewCatalog):
    dataset_id, _ = new_catalog(tenant, {})
    other_dataset_id, _ = new_catalog(tenant, {"warehouse": {}})

    read_once(store, tenant, dataset_id, [an_order(1001)], None)

    assert (deliveries(store, tenant, dataset_id), deliveries(store, tenant, other_dataset_id)) == ([], [])


def test_a_seal_that_stores_no_version_makes_no_delivery(store: Store, tenant: Context, new_catalog: NewCatalog):
    dataset_id, _ = new_catalog(tenant, {"warehouse": {}})
    read_once(store, tenant, dataset_id, [an_order(1001)], None)

    read_once(store, tenant, dataset_id, [an_order(1001)], None)

    assert len(deliveries(store, tenant, dataset_id)) == 1


def test_a_route_switched_off_gets_no_delivery(
    store: Store, tenant: Context, new_catalog: NewCatalog, set_setting: SetSetting
):
    dataset_id, routes = new_catalog(tenant, {"warehouse": {}})
    set_setting(tenant, routes["warehouse"], "on", "off")

    read_once(store, tenant, dataset_id, [an_order(1001)], None)

    assert deliveries(store, tenant, dataset_id) == []


def test_a_route_the_code_switches_off_gets_no_delivery(store: Store, tenant: Context, new_catalog: NewCatalog):
    dataset_id, _ = new_catalog(tenant, {"warehouse": {"settings": {"on": "off"}}})

    read_once(store, tenant, dataset_id, [an_order(1001)], None)

    assert deliveries(store, tenant, dataset_id) == []


def test_an_operator_switching_on_a_route_the_code_switches_off_wins(
    store: Store, tenant: Context, new_catalog: NewCatalog, set_setting: SetSetting
):
    dataset_id, routes = new_catalog(tenant, {"warehouse": {"settings": {"on": "off"}}})
    set_setting(tenant, routes["warehouse"], "on", "on")

    read_once(store, tenant, dataset_id, [an_order(1001)], None)

    assert len(deliveries(store, tenant, dataset_id)) == 1


def test_a_paused_route_still_gets_its_delivery(
    store: Store, tenant: Context, new_catalog: NewCatalog, set_setting: SetSetting
):
    dataset_id, routes = new_catalog(tenant, {"warehouse": {}})
    set_setting(tenant, routes["warehouse"], "paused-until", "2999-01-01T00:00:00+00:00")

    read_once(store, tenant, dataset_id, [an_order(1001)], None)

    assert [made.state for made in deliveries(store, tenant, dataset_id)] == ["waiting"]


def test_a_route_no_longer_in_the_code_gets_no_delivery(store: Store, tenant: Context, new_catalog: NewCatalog):
    dataset_id, routes = new_catalog(tenant, {"warehouse": {}})
    with store.transaction(tenant) as tx:
        tx.update(CATALOG_ENTRY, {"id": routes["warehouse"]}, {"is_in_code": False}, 1)

    read_once(store, tenant, dataset_id, [an_order(1001)], None)

    assert deliveries(store, tenant, dataset_id) == []


def test_a_route_that_replaces_whole_slices_gets_the_slices_state(
    store: Store, tenant: Context, new_catalog: NewCatalog
):
    dataset_id, _ = new_catalog(tenant, {"warehouse": {"write_mode": "replace_slice"}})

    read_once(store, tenant, dataset_id, [an_order(1001)], None)

    assert [made.content for made in deliveries(store, tenant, dataset_id)] == ["state"]


def test_a_record_moved_out_of_a_slice_sends_the_old_slices_state(
    store: Store, tenant: Context, new_catalog: NewCatalog
):
    dataset_id, _ = new_catalog(tenant, {"warehouse": {"write_mode": "replace_slice"}})
    [first] = read_once(store, tenant, dataset_id, [an_order(1001)], None)

    read_once(store, tenant, dataset_id, [an_order(1001, day="2026-10-19")], None)

    moved_out = [made for made in deliveries(store, tenant, dataset_id) if made.kind == "moved_out"]
    assert [(made.partition_id, made.version_id, made.content, made.commit_number) for made in moved_out] == [
        (first.partition_id, None, "state", 2)
    ]


def test_a_record_moved_out_of_a_slice_sends_no_old_slice_to_a_route_of_changes(
    store: Store, tenant: Context, new_catalog: NewCatalog
):
    dataset_id, _ = new_catalog(tenant, {"warehouse": {}})
    read_once(store, tenant, dataset_id, [an_order(1001)], None)

    read_once(store, tenant, dataset_id, [an_order(1001, day="2026-10-19")], None)

    assert [made.kind for made in deliveries(store, tenant, dataset_id)] == ["live", "live"]


@dataclass(frozen=True)
class HoldRow:
    kind: str
    route_id: UUID
    delivery_state: str
    state: str


@pytest.mark.parametrize("approval", ["every-delivery", "always", "per-record"])  # per-record whole, as before the gate
def test_a_route_needing_approval_gets_its_delivery_held(
    store: Store, tenant: Context, new_catalog: NewCatalog, set_setting: SetSetting, approval: str
):
    dataset_id, routes = new_catalog(tenant, {"warehouse": {}})
    set_setting(tenant, routes["warehouse"], "approval", approval)

    read_once(store, tenant, dataset_id, [an_order(1001)], None)

    with store.transaction(tenant) as tx:
        holds = tx.fetch_all(
            HoldRow,
            "SELECT h.kind, h.route_id, d.state AS delivery_state, h.state FROM fcon.hold h"
            " JOIN fcon.delivery d ON d.tenant_id = h.tenant_id AND d.id = h.delivery_id"
            " WHERE h.tenant_id = %(tenant_id)s AND d.tenant_id = %(tenant_id)s AND h.dataset_id = %(dataset_id)s",
            {"dataset_id": dataset_id},
        )
    assert [(hold.kind, hold.route_id, hold.delivery_state, hold.state) for hold in holds] == [
        ("delivery", routes["warehouse"], "held", "waiting")
    ]


@pytest.mark.parametrize("approval", ["exceptions", "by-group", "watch", "never"])
def test_a_route_in_any_other_mode_gets_its_delivery_waiting_to_be_sent(
    store: Store, tenant: Context, new_catalog: NewCatalog, set_setting: SetSetting, approval: str
):
    dataset_id, routes = new_catalog(tenant, {"warehouse": {}})
    set_setting(tenant, routes["warehouse"], "approval", approval)

    read_once(store, tenant, dataset_id, [an_order(1001)], None)

    assert [made.state for made in deliveries(store, tenant, dataset_id)] == ["waiting"]


def test_a_moved_out_delivery_needing_approval_is_held_too(
    store: Store, tenant: Context, new_catalog: NewCatalog, set_setting: SetSetting
):
    dataset_id, routes = new_catalog(tenant, {"warehouse": {"write_mode": "replace_slice"}})
    set_setting(tenant, routes["warehouse"], "approval", "always")
    read_once(store, tenant, dataset_id, [an_order(1001)], None)

    read_once(store, tenant, dataset_id, [an_order(1001, day="2026-10-19")], None)

    assert {made.state for made in deliveries(store, tenant, dataset_id) if made.kind == "moved_out"} == {"held"}


def fail_first_delivery(store: Store, tenant: Context, dataset_id: UUID) -> UUID:
    with store.transaction(tenant) as tx:
        found = tx.fetch_one(
            Id,
            "SELECT id FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s"
            " ORDER BY id LIMIT 1",
            {"dataset_id": dataset_id},
        )
        assert found is not None
        ledger.move(tx, ledger.read(tx, found.id), "applying")
        ledger.move(tx, ledger.read(tx, found.id), "failed")
    return found.id


def state_of(store: Store, tenant: Context, delivery_id: UUID) -> str:
    with store.transaction(tenant) as tx:
        return ledger.read(tx, delivery_id).state


def test_a_complete_version_supersedes_a_failed_delivery_when_the_route_says_so(
    store: Store, tenant: Context, new_catalog: NewCatalog, set_setting: SetSetting
):
    dataset_id, routes = new_catalog(tenant, {"warehouse": {}})
    set_setting(tenant, routes["warehouse"], "supersede-automatically", "on")
    read_once(store, tenant, dataset_id, [an_order(1001)], None)
    failed = fail_first_delivery(store, tenant, dataset_id)

    read_once(store, tenant, dataset_id, [an_order(1001, amount="12.00")], [ON_18_OCT])

    assert state_of(store, tenant, failed) == "superseded"


def test_the_superseding_delivery_sends_the_slices_state(
    store: Store, tenant: Context, new_catalog: NewCatalog, set_setting: SetSetting
):
    dataset_id, routes = new_catalog(tenant, {"warehouse": {}})
    set_setting(tenant, routes["warehouse"], "supersede-automatically", "on")
    read_once(store, tenant, dataset_id, [an_order(1001)], None)
    fail_first_delivery(store, tenant, dataset_id)

    read_once(store, tenant, dataset_id, [an_order(1001, amount="12.00")], [ON_18_OCT])

    assert [made.content for made in deliveries(store, tenant, dataset_id)] == ["changes", "state"]


def test_a_changes_only_version_never_supersedes_a_failed_delivery(
    store: Store, tenant: Context, new_catalog: NewCatalog, set_setting: SetSetting
):
    dataset_id, routes = new_catalog(tenant, {"warehouse": {}})
    set_setting(tenant, routes["warehouse"], "supersede-automatically", "on")
    read_once(store, tenant, dataset_id, [an_order(1001)], None)
    failed = fail_first_delivery(store, tenant, dataset_id)

    read_once(store, tenant, dataset_id, [an_order(1001, amount="12.00")], None)

    assert (state_of(store, tenant, failed), [m.content for m in deliveries(store, tenant, dataset_id)]) == (
        "failed",
        ["changes", "changes"],
    )


def test_a_failed_delivery_stays_failed_unless_the_route_supersedes_automatically(
    store: Store, tenant: Context, new_catalog: NewCatalog
):
    dataset_id, _ = new_catalog(tenant, {"warehouse": {}})
    read_once(store, tenant, dataset_id, [an_order(1001)], None)
    failed = fail_first_delivery(store, tenant, dataset_id)

    read_once(store, tenant, dataset_id, [an_order(1001, amount="12.00")], [ON_18_OCT])

    assert state_of(store, tenant, failed) == "failed"


def test_a_failed_delivery_of_another_slice_is_not_superseded(
    store: Store, tenant: Context, new_catalog: NewCatalog, set_setting: SetSetting
):
    dataset_id, routes = new_catalog(tenant, {"warehouse": {}})
    set_setting(tenant, routes["warehouse"], "supersede-automatically", "on")
    read_once(store, tenant, dataset_id, [an_order(1001)], None)
    failed = fail_first_delivery(store, tenant, dataset_id)

    read_once(store, tenant, dataset_id, [an_order(1002, day="2026-10-19")], [ON_19_OCT])

    assert state_of(store, tenant, failed) == "failed"


def test_a_superseded_delivery_names_the_one_that_superseded_it(
    store: Store, tenant: Context, new_catalog: NewCatalog, set_setting: SetSetting
):
    dataset_id, routes = new_catalog(tenant, {"warehouse": {}})
    set_setting(tenant, routes["warehouse"], "supersede-automatically", "on")
    read_once(store, tenant, dataset_id, [an_order(1001)], None)
    failed = fail_first_delivery(store, tenant, dataset_id)

    read_once(store, tenant, dataset_id, [an_order(1001, amount="12.00")], [ON_18_OCT])

    with store.transaction(tenant) as tx:
        found = tx.fetch_one(
            Id,
            "SELECT superseded_by_id AS id FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": failed},
        )
    assert found is not None and found.id == deliveries_ids(store, tenant, dataset_id)[-1]


def deliveries_ids(store: Store, tenant: Context, dataset_id: UUID) -> list[UUID]:
    with store.transaction(tenant) as tx:
        return [
            row.id
            for row in tx.fetch_all(
                Id,
                "SELECT id FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s"
                " ORDER BY id",
                {"dataset_id": dataset_id},
            )
        ]


@dataclass(frozen=True)
class Pin:
    commit_number: int
    reason: str


def test_a_delivery_of_a_slices_state_pins_its_commit(store: Store, tenant: Context, new_catalog: NewCatalog):
    dataset_id, _ = new_catalog(tenant, {"warehouse": {"write_mode": "replace_slice"}})

    read_once(store, tenant, dataset_id, [an_order(1001)], None)

    [delivery_id] = deliveries_ids(store, tenant, dataset_id)
    with store.transaction(tenant) as tx:
        pins = tx.fetch_all(
            Pin,
            "SELECT commit_number, reason FROM fcon.snapshot_pin"
            " WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s",
            {"dataset_id": dataset_id},
        )
    assert pins == [Pin(1, f"delivery {delivery_id}")]


def test_a_delivery_of_changes_pins_nothing(store: Store, tenant: Context, new_catalog: NewCatalog):
    dataset_id, _ = new_catalog(tenant, {"warehouse": {}})

    read_once(store, tenant, dataset_id, [an_order(1001)], None)

    with store.transaction(tenant) as tx:
        pins = tx.fetch_all(
            Pin,
            "SELECT commit_number, reason FROM fcon.snapshot_pin"
            " WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s",
            {"dataset_id": dataset_id},
        )
    assert pins == []


def test_records_moved_out_of_one_slice_to_two_send_its_state_once(
    store: Store, tenant: Context, new_catalog: NewCatalog
):
    dataset_id, _ = new_catalog(tenant, {"warehouse": {"write_mode": "replace_slice"}})
    read_once(store, tenant, dataset_id, [an_order(1001), an_order(1002)], None)

    read_once(store, tenant, dataset_id, [an_order(1001, day="2026-10-19"), an_order(1002, day="2026-10-20")], None)

    assert [made.kind for made in deliveries(store, tenant, dataset_id)].count("moved_out") == 1


def test_a_version_held_for_approval_supersedes_nothing(
    store: Store, tenant: Context, new_catalog: NewCatalog, set_setting: SetSetting
):
    dataset_id, routes = new_catalog(tenant, {"warehouse": {}})
    set_setting(tenant, routes["warehouse"], "supersede-automatically", "on")
    read_once(store, tenant, dataset_id, [an_order(1001)], None)
    failed = fail_first_delivery(store, tenant, dataset_id)
    set_setting(tenant, routes["warehouse"], "approval", "always")

    read_once(store, tenant, dataset_id, [an_order(1001, amount="12.00")], [ON_18_OCT])

    assert state_of(store, tenant, failed) == "failed"
