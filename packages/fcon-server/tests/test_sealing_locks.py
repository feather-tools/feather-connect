"""Sealing's locks between two workers (stored-versions, design decision 6, ADR 0024).

Each test holds a lock in one transaction, on a thread of its own, and checks what a seal on
another does meanwhile: it waits for the sealing lock, takes its locks in partition id order,
numbers its commit only after a lower one is committed, and leaves nothing behind when it fails.
"""

import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import psycopg
import pytest

from fcon_sdk.core.partitions import Field, Scheme
from fcon_server.data import sealing
from fcon_server.data.partitions import ensure_partition
from fcon_server.data.reading import Read, start_read
from fcon_server.data.sealing import SEALING_LOCK_CLASS, SliceResult, lock_dataset, lock_partitions
from fcon_server.data.versions import Dataset
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store, Transaction

pytestmark = pytest.mark.database

BY_DAY = Scheme((Field("day", "day", "ordered_at"),))
WAIT_S = 0.5  # long enough for a seal that is not blocked to finish on a slow machine
MOST_S = 30.0


def an_order(order_id: int, day: str = "2026-10-18") -> dict[str, object]:
    return {"order_id": order_id, "ordered_at": f"{day}T09:30:00+00:00", "amount": Decimal("10.00")}


def orders() -> Dataset:
    return Dataset(id=new_id(), key_field="order_id", scheme=BY_DAY)


def a_read(store: Store, tenant: Context, dataset: Dataset, order_id: int, day: str = "2026-10-18") -> Read:
    read = start_read(store, tenant, dataset)
    read.add([an_order(order_id, day)])
    return read


@contextmanager
def held(store: Store, tenant: Context, hold: Callable[[Transaction], None]) -> Generator[None]:
    """Runs `hold` in a transaction on its own thread, keeps that transaction open, and commits it at the end."""
    taken, release = threading.Event(), threading.Event()

    def work() -> None:
        with store.transaction(tenant) as tx:
            hold(tx)
            taken.set()
            release.wait(MOST_S)

    thread = threading.Thread(target=work)
    thread.start()
    assert taken.wait(MOST_S)
    try:
        yield
    finally:
        release.set()
        thread.join(MOST_S)


class Background:
    """A seal run on a thread of its own, so the test can see whether it waits."""

    def __init__(self, read: Read) -> None:
        self.results: list[SliceResult] = []
        self.error: BaseException | None = None
        self._read = read
        self._thread = threading.Thread(target=self._run)
        self._thread.start()

    def _run(self) -> None:
        try:
            self.results = self._read.seal()
        except BaseException as err:  # noqa: BLE001  # kept for the test to see
            self.error = err

    def is_waiting(self) -> bool:
        self._thread.join(WAIT_S)
        return self._thread.is_alive()

    def finish(self) -> list[SliceResult]:
        self._thread.join(MOST_S)
        assert self.error is None
        return self.results


@dataclass(frozen=True)
class Locked:
    locked: bool


def is_lock_free(store: Store, tenant: Context, partition_id: UUID) -> bool:
    with store.transaction(tenant) as tx:
        row = tx.fetch_one(
            Locked,
            "SELECT pg_try_advisory_xact_lock(%(lock_class)s, hashtext(%(tenant_id)s || ':' || %(partition_id)s::text))"
            " AS locked",
            {"lock_class": SEALING_LOCK_CLASS, "partition_id": partition_id},
        )
    return row is not None and row.locked


@dataclass(frozen=True)
class Commit:
    commit_number: int


def visible_commits(store: Store, tenant: Context, dataset: Dataset) -> list[int]:
    with store.transaction(tenant) as tx:
        rows = tx.fetch_all(
            Commit,
            "SELECT commit_number FROM fcon.version WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s"
            " AND state = 'sealed' ORDER BY commit_number",
            {"dataset_id": dataset.id},
        )
    return [row.commit_number for row in rows]


def partition_of(store: Store, tenant: Context, dataset: Dataset, day: str) -> UUID:
    with store.transaction(tenant) as tx:
        return ensure_partition(tx, dataset.id, BY_DAY, {"day": day}).id


# -- the sealing lock ------------------------------------------------------------------------------


def test_a_seal_waits_while_another_holds_its_slices_sealing_lock(store: Store, tenant: Context):
    dataset = orders()
    partition_id = partition_of(store, tenant, dataset, "2026-10-18")
    read = a_read(store, tenant, dataset, 1001)

    with held(store, tenant, lambda tx: lock_partitions(tx, [partition_id])):
        seal = Background(read)
        assert seal.is_waiting()

    assert [result.number for result in seal.finish()] == [1]


def test_sealing_locks_are_taken_in_partition_id_order_whatever_the_order_given(store: Store, tenant: Context):
    low, high = sorted([new_id(), new_id()])
    started = threading.Event()

    def lock_high_first() -> None:
        with store.transaction(tenant) as tx:
            started.set()
            lock_partitions(tx, [high, low])

    with held(store, tenant, lambda tx: lock_partitions(tx, [low])):
        waiting = threading.Thread(target=lock_high_first)
        waiting.start()
        assert started.wait(MOST_S)
        waiting.join(WAIT_S)
        assert is_lock_free(store, tenant, high)
    waiting.join(MOST_S)


def test_two_seals_locking_the_same_slices_in_opposite_order_do_not_deadlock(store: Store, tenant: Context):
    first, second = new_id(), new_id()
    errors: list[BaseException] = []

    def lock(partition_ids: list[UUID]) -> None:
        try:
            for _ in range(20):
                with store.transaction(tenant) as tx:
                    lock_partitions(tx, partition_ids)
        except BaseException as err:  # noqa: BLE001  # kept for the test to see
            errors.append(err)

    threads = [threading.Thread(target=lock, args=(order,)) for order in ([first, second], [second, first])]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(MOST_S)

    assert errors == []


def test_a_slice_whose_labels_change_while_it_waits_to_seal_still_seals(store: Store, tenant: Context):
    dataset = orders()
    partition_id = partition_of(store, tenant, dataset, "2026-10-18")
    read = a_read(store, tenant, dataset, 1001)

    with held(store, tenant, lambda tx: lock_partitions(tx, [partition_id])):
        seal = Background(read)
        assert seal.is_waiting()
        with store.transaction(tenant) as tx:
            ensure_partition(tx, dataset.id, BY_DAY, {"day": "2026-10-18"}, {"day": "Launch day"})

    assert [result.number for result in seal.finish()] == [1]


# -- commit numbers --------------------------------------------------------------------------------


def take_next_commit_number(dataset: Dataset) -> Callable[[Transaction], None]:
    def take(tx: Transaction) -> None:
        tx.execute(
            "UPDATE fcon.dataset_progress SET last_commit_number = last_commit_number + 1"
            " WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s",
            {"dataset_id": dataset.id},
        )

    return take


def test_a_seal_waits_for_a_lower_commit_number_to_be_committed(store: Store, tenant: Context):
    dataset = orders()
    a_read(store, tenant, dataset, 1001).seal()
    read = a_read(store, tenant, dataset, 1002, day="2026-10-19")

    with held(store, tenant, take_next_commit_number(dataset)):
        seal = Background(read)
        assert seal.is_waiting()
        assert visible_commits(store, tenant, dataset) == [1]

    assert [result.commit_number for result in seal.finish()] == [3]


@dataclass(frozen=True)
class Count:
    count: int


def lock_slice_row(partition_id: UUID) -> Callable[[Transaction], None]:
    def lock(tx: Transaction) -> None:
        tx.execute(
            "SELECT id FROM fcon.partition WHERE tenant_id = %(tenant_id)s AND id = %(id)s FOR NO KEY UPDATE",
            {"id": partition_id},
        )

    return lock


def is_progress_free(database_url: str, dataset: Dataset) -> bool:
    with psycopg.connect(database_url) as connection:
        try:
            connection.execute(
                "SELECT 1 FROM fcon.dataset_progress WHERE dataset_id = %s FOR UPDATE NOWAIT", (dataset.id,)
            )
        except psycopg.errors.LockNotAvailable:
            return False
    return True


def test_a_seal_that_found_nothing_locks_its_slices_before_the_datasets_progress(
    store: Store, tenant: Context, database_url: str
):
    """In the same order as a seal that stores a version, so the two never deadlock (adversarial B7)."""
    dataset = orders()
    a_read(store, tenant, dataset, 1001).seal()  # the dataset's progress row exists
    partition_id = partition_of(store, tenant, dataset, "2026-10-18")

    def seal_nothing() -> None:
        with store.transaction(tenant) as tx:
            sealing.seal_in(tx, dataset, new_id(), started_at=datetime.now(UTC), slices_read=[partition_id])

    with held(store, tenant, lock_slice_row(partition_id)):
        seal = threading.Thread(target=seal_nothing)
        seal.start()
        seal.join(WAIT_S)
        assert seal.is_alive()
        free = is_progress_free(database_url, dataset)
    seal.join(MOST_S)

    assert free


def test_a_seal_that_fails_leaves_its_version_open(store: Store, tenant: Context, monkeypatch: pytest.MonkeyPatch):
    dataset = orders()
    read = a_read(store, tenant, dataset, 1001)
    monkeypatch.setattr(sealing, "_commit", crash)

    with pytest.raises(RuntimeError):
        read.seal()

    with store.transaction(tenant) as tx:
        row = tx.fetch_one(
            Count,
            "SELECT count(*) FROM fcon.version WHERE tenant_id = %(tenant_id)s AND read_id = %(read_id)s"
            " AND state = 'open'",
            {"read_id": read.read_id},
        )
    assert row == Count(1)


def test_a_seal_that_fails_leaves_record_state_untouched(
    store: Store, tenant: Context, monkeypatch: pytest.MonkeyPatch
):
    dataset = orders()
    read = a_read(store, tenant, dataset, 1001)
    monkeypatch.setattr(sealing, "_commit", crash)

    with pytest.raises(RuntimeError):
        read.seal()

    with store.transaction(tenant) as tx:
        row = tx.fetch_one(
            Count,
            "SELECT count(*) FROM fcon.record_state WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s",
            {"dataset_id": dataset.id},
        )
    assert row == Count(0)


def crash(*_: object) -> None:
    """Stands for a worker dying inside the seal, after record state is written and before the commit number."""
    raise RuntimeError("the worker died")


# -- a dataset read from a table: its seals run one at a time (#94, design decision 2) -----------------

BY_STORE = Scheme((Field("store", "value", "store"),))


@dataclass(frozen=True)
class Held:
    partition_id: UUID


def test_two_stores_sealing_one_new_key_at_once_leave_it_the_first_stores(store: Store, tenant: Context):
    dataset = Dataset(
        id=new_id(), key_field="order_id", scheme=BY_STORE, row_field="store", row_names=("store-01", "store-02")
    )
    earlier = start_read(store, tenant, dataset)  # the dataset's progress row exists: nothing else orders the seals
    earlier.add_block([{"order_id": 999, "store": "store-01", "amount": Decimal("1.00")}])
    earlier.seal()
    first = start_read(store, tenant, dataset, [{"store": "store-01"}])
    second = start_read(store, tenant, dataset, [{"store": "store-02"}])
    first.add_block([{"order_id": 1001, "store": "store-01", "amount": Decimal("10.00")}])
    second.add_block([{"order_id": 1001, "store": "store-02", "amount": Decimal("20.00")}])

    def seal_first(tx: Transaction) -> None:
        sealing.seal_in(tx, dataset, first.read_id)

    with held(store, tenant, seal_first):
        later = Background(second)
        assert later.is_waiting()
    later.finish()

    with store.transaction(tenant) as tx:
        found = tx.fetch_all(
            Held,
            "SELECT partition_id FROM fcon.record_state WHERE tenant_id = %(tenant_id)s AND dataset_id = %(id)s"
            " AND key = '1001'",
            {"id": dataset.id},
        )
        first_store = ensure_partition(tx, dataset.id, BY_STORE, {"store": "store-01"}).id
    assert found == [Held(first_store)]


def test_a_seal_of_a_table_dataset_waits_while_another_seal_holds_the_dataset(store: Store, tenant: Context):
    dataset = Dataset(id=new_id(), key_field="order_id", scheme=BY_STORE, row_field="store", row_names=("store-01",))
    read = start_read(store, tenant, dataset, [{"store": "store-01"}])
    read.add_block([{"order_id": 1001, "store": "store-01", "amount": Decimal("10.00")}])

    with held(store, tenant, lambda tx: lock_dataset(tx, dataset.id)):
        seal = Background(read)
        assert seal.is_waiting()

    assert [result.number for result in seal.finish()] == [1]
