"""Lookups pinned per delivery and per read (route-transforms, design decision 4).

The first lookup of a dataset by a delivery or a read pins the dataset's last commit; every
later lookup of it by the same owner, in this attempt or another, reads the records as of that
commit, from the snapshot.
"""

import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

import pytest
from server_kit import Ledger, a_catalog, an_order

from fcon_server.data import lookups, snapshot
from fcon_server.data.listing import slices_with_versions
from fcon_server.data.lookups import DatasetLookup, LookedUp, LookupFailedError, PinnedLookups
from fcon_server.data.reading import start_read
from fcon_server.data.versions import Dataset
from fcon_server.delivery import listing, operating
from fcon_server.delivery.ledger import DeliveryState
from fcon_server.store.context import Context
from fcon_server.store.tables import LOOKUP_PIN
from fcon_server.store.transaction import Store, Transaction

pytestmark = pytest.mark.database


@dataclass(frozen=True)
class _Package:
    package: str


def package_of(warehouse: Ledger) -> str:
    """The package that declares the ledger's dataset, `<package>.orders`."""
    found = warehouse.run(
        lambda tx: tx.fetch_one(
            _Package,
            "SELECT package FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": warehouse.dataset_id},
        )
    )
    assert found is not None
    return found.package


def delivery_lookups(warehouse: Ledger, delivery_id: UUID) -> PinnedLookups:
    """The lookups of the delivery, as its package looks datasets up."""
    return PinnedLookups(warehouse.store, warehouse.tenant, package_of(warehouse), lookups.of_delivery(delivery_id))


def amounts(found: Mapping[str, Mapping[str, object]]) -> dict[str, object]:
    return {key: record["amount"] for key, record in found.items()}


def test_a_deliverys_first_lookup_reads_the_datasets_last_commit(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001, amount="10.00"))

    found = delivery_lookups(warehouse, delivery_id).records("orders", ["1001"])

    assert amounts(found) == {"1001": "10.00"}


def test_a_later_lookup_of_the_delivery_reads_the_commit_its_first_pinned(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001, amount="10.00"))
    delivery_lookups(warehouse, delivery_id).records("orders", ["1001"])
    warehouse.read_in(an_order(1001, amount="12.00"))

    found = delivery_lookups(warehouse, delivery_id).records("orders", ["1001"])

    assert amounts(found) == {"1001": "10.00"}


def test_a_lookup_leaves_out_a_key_the_dataset_has_none_of(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))

    found = delivery_lookups(warehouse, delivery_id).records("orders", ["1001", "9999"])

    assert list(found) == ["1001"]


# -- naming a dataset (Threats: another tenant's data through a lookup) ----------------------------


def test_a_lookup_of_a_dataset_the_package_has_none_of_fails_naming_it(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))

    with pytest.raises(LookupFailedError) as raised:
        delivery_lookups(warehouse, delivery_id).records("customers", ["7"])

    assert str(raised.value) == "no dataset customers to look up"


def test_a_lookup_of_another_tenants_dataset_fails_as_one_none_has(
    store: Store, warehouse: Ledger, new_tenant: Callable[[], Context]
):
    other = new_tenant()
    other_dataset_id, routes = a_catalog(store, other, {"warehouse": {}})
    other_warehouse = Ledger(store, other, other_dataset_id, routes["warehouse"])
    other_warehouse.read_in(an_order(1001))
    delivery_id = warehouse.seal(an_order(2002))
    owner = lookups.of_delivery(delivery_id)
    as_the_other_package = PinnedLookups(store, warehouse.tenant, package_of(other_warehouse), owner)

    with pytest.raises(LookupFailedError) as raised:
        as_the_other_package.records("orders", ["1001"])

    assert str(raised.value) == "no dataset orders to look up"


# -- what is logged ---------------------------------------------------------------------------------


def test_a_pin_made_is_logged_with_the_tenant_the_dataset_and_the_commit(
    warehouse: Ledger, caplog: pytest.LogCaptureFixture
):
    delivery_id = warehouse.seal(an_order(1001, amount="10.00"))
    caplog.set_level(logging.INFO, logger="fcon.lookups")

    delivery_lookups(warehouse, delivery_id).records("orders", ["1001"])

    [line] = [record.getMessage() for record in caplog.records if record.name == "fcon.lookups"]
    assert warehouse.tenant.tenant_id in line
    assert f"{package_of(warehouse)}.orders at commit 1" in line
    assert "1001" not in line
    assert "10.00" not in line


def test_a_pin_found_is_not_logged_again(warehouse: Ledger, caplog: pytest.LogCaptureFixture):
    delivery_id = warehouse.seal(an_order(1001))
    delivery_lookups(warehouse, delivery_id).records("orders", ["1001"])
    caplog.set_level(logging.INFO, logger="fcon.lookups")

    delivery_lookups(warehouse, delivery_id).records("orders", ["1001"])

    assert [record for record in caplog.records if record.name == "fcon.lookups"] == []


# -- two attempts at once ---------------------------------------------------------------------------

MOST_S = 10.0  # the longest a test waits for a thread
WAIT_S = 0.5  # how long a lookup is given to show it waits for the other attempt's pin


@dataclass(frozen=True)
class _Count:
    count: int


def snapshot_pins_of(warehouse: Ledger) -> int:
    found = warehouse.run(
        lambda tx: tx.fetch_one(
            _Count,
            "SELECT count(*) AS count FROM fcon.snapshot_pin WHERE tenant_id = %(tenant_id)s"
            " AND dataset_id = %(dataset_id)s AND reason LIKE 'looked up%%'",
            {"dataset_id": warehouse.dataset_id},
        )
    )
    assert found is not None
    return found.count


def test_a_lookup_racing_another_attempts_first_reads_the_commit_that_attempt_pinned(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001, amount="10.00"))
    warehouse.read_in(an_order(1001, amount="12.00"))
    pinning, release = threading.Event(), threading.Event()
    answers: list[dict[str, object]] = []

    def other_attempt() -> None:
        with warehouse.store.transaction(warehouse.tenant) as tx:
            values = {"delivery_id": delivery_id, "dataset_id": warehouse.dataset_id, "commit_number": 1}
            tx.insert(LOOKUP_PIN, values)
            pinning.set()
            release.wait(MOST_S)

    def this_attempt() -> None:
        answers.append(amounts(delivery_lookups(warehouse, delivery_id).records("orders", ["1001"])))

    other, this = threading.Thread(target=other_attempt), threading.Thread(target=this_attempt)
    other.start()
    assert pinning.wait(MOST_S)
    this.start()
    this.join(WAIT_S)
    release.set()
    other.join(MOST_S)
    this.join(MOST_S)

    assert answers == [{"1001": "10.00"}]
    assert snapshot_pins_of(warehouse) == 0


# -- letting the snapshot pins go -------------------------------------------------------------------


def test_a_failed_delivery_keeps_its_lookups_readable(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))
    delivery_lookups(warehouse, delivery_id).records("orders", ["1001"])

    warehouse.move(delivery_id, "applying", "failed")

    assert snapshot_pins_of(warehouse) == 1


@pytest.mark.parametrize(
    "moves",
    [
        ("applying", "applied"),
        ("skipped",),
        ("applying", "failed", "superseded"),
        ("applying", "applied", "reversing", "reversed"),
    ],
    ids=lambda moves: moves[-1],
)
def test_a_delivery_that_ends_lets_its_lookups_snapshot_pins_go(warehouse: Ledger, moves: tuple[DeliveryState, ...]):
    delivery_id = warehouse.seal(an_order(1001))
    delivery_lookups(warehouse, delivery_id).records("orders", ["1001"])

    warehouse.move(delivery_id, *moves)

    assert snapshot_pins_of(warehouse) == 0


# -- a replay ---------------------------------------------------------------------------------------


def test_a_replay_reads_what_the_delivery_it_replays_looked_up(warehouse: Ledger):
    warehouse.read_in(an_order(2002, day="2026-10-19", amount="10.00"))
    delivery_id = warehouse.seal(an_order(1001, day="2026-10-18"))
    delivery_lookups(warehouse, delivery_id).records("orders", ["2002"])
    warehouse.apply(delivery_id)
    warehouse.read_in(an_order(2002, day="2026-10-19", amount="12.00"))

    replay = warehouse.run(lambda tx: operating.replay(tx, delivery_id, "the warehouse lost it"))

    assert amounts(delivery_lookups(warehouse, replay).records("orders", ["2002"])) == {"2002": "10.00"}
    assert snapshot_pins_of(warehouse) == 1


@dataclass(frozen=True)
class _Slice:
    id: UUID


def slice_of_day(warehouse: Ledger, day: str) -> UUID:
    """The id of the dataset's slice of that day."""
    found = warehouse.run(
        lambda tx: tx.fetch_one(
            _Slice,
            "SELECT id FROM fcon.partition WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s"
            " AND \"values\" ->> 'day' = %(day)s",
            {"dataset_id": warehouse.dataset_id, "day": day},
        )
    )
    assert found is not None
    return found.id


# -- one read of a looked-up dataset per attempt ---------------------------------------------------


def test_a_key_the_attempt_looked_up_before_is_answered_as_it_was_then(warehouse: Ledger):
    warehouse.read_in(an_order(2002, day="2026-10-19"))
    looked_up_slice = slice_of_day(warehouse, "2026-10-19")
    snapshot.compact(warehouse.store, warehouse.tenant, warehouse.dataset, looked_up_slice)
    delivery_id = warehouse.seal(an_order(1001, day="2026-10-18", amount="10.00"))
    attempts_lookups = delivery_lookups(warehouse, delivery_id)
    attempts_lookups.records("orders", ["2002"])
    warehouse.run(lambda tx: lookups.release(tx, lookups.of_delivery(delivery_id)))
    warehouse.read_in(an_order(2002, day="2026-10-19", amount="12.00"))
    snapshot.compact(warehouse.store, warehouse.tenant, warehouse.dataset, looked_up_slice)  # the pinned state is gone

    found = attempts_lookups.records("orders", ["2002"])

    assert amounts(found) == {"2002": "10.00"}


def test_an_attempt_reads_only_the_keys_it_has_not_looked_up_yet(warehouse: Ledger, monkeypatch: pytest.MonkeyPatch):
    delivery_id = warehouse.seal(an_order(1001), an_order(2002))
    real = snapshot.records_as_of
    asked: list[list[str]] = []

    def counted(tx: Transaction, dataset: Dataset, keys: Sequence[str], commit_number: int) -> snapshot.Content:
        asked.append(sorted(keys))
        return real(tx, dataset, keys, commit_number)

    monkeypatch.setattr(snapshot, "records_as_of", counted)
    attempts_lookups = delivery_lookups(warehouse, delivery_id)
    attempts_lookups.records("orders", ["2002", "9999"])

    found = attempts_lookups.records("orders", ["2002", "9999", "1001"])

    assert (sorted(found), asked) == (["1001", "2002"], [["2002", "9999"], ["1001"]])


@dataclass(frozen=True)
class _Id:
    id: UUID


# What an attempt's lease renewal takes on its delivery's row, failing at once when another holds it.
_LOCK_NOW = "SELECT id FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND id = %(id)s FOR UPDATE NOWAIT"


def test_a_deliverys_row_is_not_locked_while_its_lookup_reads_the_dataset(
    warehouse: Ledger, monkeypatch: pytest.MonkeyPatch
):
    delivery_id = warehouse.seal(an_order(1001))
    real = snapshot.records_as_of
    renewals: list[UUID] = []

    def read_while_renewing(
        tx: Transaction, dataset: Dataset, keys: Sequence[str], commit_number: int
    ) -> snapshot.Content:
        locked = warehouse.run(lambda other: other.fetch_one(_Id, _LOCK_NOW, {"id": delivery_id}))
        assert locked is not None
        renewals.append(locked.id)
        return real(tx, dataset, keys, commit_number)

    monkeypatch.setattr(snapshot, "records_as_of", read_while_renewing)

    delivery_lookups(warehouse, delivery_id).records("orders", ["1001"])

    assert renewals == [delivery_id]


# -- an owner that has ended looks nothing up -------------------------------------------------------


@pytest.mark.parametrize("looked_up_before", [False, True], ids=["first lookup", "pinned before"])
def test_a_lookup_by_a_delivery_that_has_ended_fails_taking_no_snapshot_pin(warehouse: Ledger, looked_up_before: bool):
    delivery_id = warehouse.seal(an_order(1001))
    if looked_up_before:
        delivery_lookups(warehouse, delivery_id).records("orders", ["1001"])
    warehouse.apply(delivery_id)

    with pytest.raises(LookupFailedError, match="no lookup of orders: the delivery has ended"):
        delivery_lookups(warehouse, delivery_id).records("orders", ["1001"])

    assert snapshot_pins_of(warehouse) == 0


def test_a_lookup_of_state_compaction_removed_fails_naming_why(warehouse: Ledger):
    warehouse.read_in(an_order(2002, day="2026-10-19", amount="10.00"))
    looked_up_slice = slice_of_day(warehouse, "2026-10-19")
    snapshot.compact(warehouse.store, warehouse.tenant, warehouse.dataset, looked_up_slice)
    delivery_id = warehouse.seal(an_order(1001, day="2026-10-18"))
    delivery_lookups(warehouse, delivery_id).records("orders", ["2002"])
    warehouse.apply(delivery_id)
    warehouse.read_in(an_order(2002, day="2026-10-19", amount="12.00"))
    snapshot.compact(warehouse.store, warehouse.tenant, warehouse.dataset, looked_up_slice)
    replay = warehouse.run(lambda tx: operating.replay(tx, delivery_id, "the warehouse lost it"))

    with pytest.raises(LookupFailedError, match="orders cannot be looked up as pinned: the base of .* is expired"):
        delivery_lookups(warehouse, replay).records("orders", ["2002"])


# -- a read -----------------------------------------------------------------------------------------


def test_a_sealed_read_lets_its_lookups_snapshot_pins_go(warehouse: Ledger):
    warehouse.read_in(an_order(1001))
    read = start_read(warehouse.store, warehouse.tenant, warehouse.dataset)
    owner = lookups.of_read(read.read_id)
    PinnedLookups(warehouse.store, warehouse.tenant, package_of(warehouse), owner).records("orders", ["1001"])
    read.add([an_order(1002)])

    read.seal()

    assert snapshot_pins_of(warehouse) == 0


def read_lookups(warehouse: Ledger, read_id: UUID) -> PinnedLookups:
    """The lookups of the read, as its package looks datasets up."""
    return PinnedLookups(warehouse.store, warehouse.tenant, package_of(warehouse), lookups.of_read(read_id))


def test_a_cleaned_up_read_lets_its_lookups_snapshot_pins_go(warehouse: Ledger):
    warehouse.read_in(an_order(1001))
    read = start_read(warehouse.store, warehouse.tenant, warehouse.dataset)
    read_lookups(warehouse, read.read_id).records("orders", ["1001"])
    read.add([an_order(1002)])

    read.clean_up()

    assert snapshot_pins_of(warehouse) == 0


def test_a_read_retried_after_its_clean_up_holds_the_commit_its_first_attempt_pinned(warehouse: Ledger):
    warehouse.read_in(an_order(1001, amount="10.00"))
    read = start_read(warehouse.store, warehouse.tenant, warehouse.dataset)
    read_lookups(warehouse, read.read_id).records("orders", ["1001"])
    read.clean_up()
    warehouse.read_in(an_order(1001, amount="12.00"))

    found = read_lookups(warehouse, read.read_id).records("orders", ["1001"])

    assert amounts(found) == {"1001": "10.00"}
    assert snapshot_pins_of(warehouse) == 1


def test_a_lookup_by_a_sealed_read_fails_taking_no_snapshot_pin(warehouse: Ledger):
    warehouse.read_in(an_order(1001))
    read = start_read(warehouse.store, warehouse.tenant, warehouse.dataset)
    read.add([an_order(1002)])
    read.seal()

    with pytest.raises(LookupFailedError, match="no lookup of orders: the read is sealed"):
        read_lookups(warehouse, read.read_id).records("orders", ["1001"])

    assert snapshot_pins_of(warehouse) == 0


# -- a lookup in the hub's own process (`fcon data deliver`) ----------------------------------------


def test_a_dataset_lookup_gives_each_record_and_none_for_a_key_the_dataset_has_none_of(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001, amount="10.00"))
    orders = DatasetLookup(delivery_lookups(warehouse, delivery_id), "orders")

    found = orders.get_many(["1001", "9999"])

    assert (found["1001"] or {}).get("amount") == "10.00"
    assert found["9999"] is None


def test_a_dataset_lookup_of_a_dataset_the_package_has_none_of_is_a_programming_error(warehouse: Ledger):
    delivery_id = warehouse.seal(an_order(1001))

    with pytest.raises(KeyError, match="no dataset customers to look up"):
        DatasetLookup(delivery_lookups(warehouse, delivery_id), "customers").get("7")


# -- what is shown ----------------------------------------------------------------------------------


def test_a_delivery_is_listed_with_the_version_and_commit_of_each_dataset_it_looked_up(warehouse: Ledger):
    package = package_of(warehouse)
    delivery_id = warehouse.seal(an_order(1001))
    delivery_lookups(warehouse, delivery_id).records("orders", ["1001"])
    warehouse.read_in(an_order(1001, amount="12.00"))

    found = warehouse.run(lambda tx: listing.deliveries(tx, f"{package}.warehouse"))

    [shown] = [each for each in found.deliveries if each.id == delivery_id]
    assert shown.lookups == [LookedUp(f"{package}.orders", 1, 1)]


def test_a_version_is_listed_with_the_version_and_commit_of_each_dataset_its_read_looked_up(warehouse: Ledger):
    package = package_of(warehouse)
    warehouse.read_in(an_order(1001))
    read = start_read(warehouse.store, warehouse.tenant, warehouse.dataset)
    owner = lookups.of_read(read.read_id)
    PinnedLookups(warehouse.store, warehouse.tenant, package, owner).records("orders", ["1001"])
    read.add([an_order(1002)])
    read.seal()

    [shown] = slices_with_versions(warehouse.store, warehouse.tenant, warehouse.dataset)

    assert [version.lookups for version in shown.versions] == [[], [LookedUp(f"{package}.orders", 1, 1)]]
