"""A deliver task whose delivery is judged on its way (approval-gate, design decisions 1 to 3): held, or sent in part, by a real host.

What the gate decides is tested in `test_delivery_gate`; here is what the worker adds: the host
asked to shape, to say what the destination has and to write, and the task ended with the delivery.
Each test's package reads its misbehaviour from marker files, as `test_worker_deliveries`' does.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb
from test_worker_deliveries import Warehouse, deliver

from fcon_server.data.blocks import decode_records
from fcon_server.data.reading import start_read
from fcon_server.data.versions import Dataset
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.worker.hosts import Host, HostedCode, start_host

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

DATASETS = """
import json, os, time
from pathlib import Path

import fcon_sdk as fc
from fcon_sdk.testing import MemorySource

FOLDER = Path(%(folder)r)


def _switched(name):
    return (FOLDER / name).exists()


class Warehouse(fc.Destination):
    write_mode = "upsert"
    # Writes each change it gets to received.jsonl; says every order costs 5 there now.

    repeat_safe = "update_by_key"
    deletes = "skip"

    def current(self, ctx, changes):
        if _switched("crash-reading"):
            os._exit(70)
        if _switched("busy-reading"):
            raise fc.Retry(reason="the warehouse is busy")
        while _switched("hang-reading"):
            time.sleep(0.1)
        return {change.change_id: {"id": change.key, "amount": 5} for change in changes}

    def write(self, ctx, block):
        if _switched("refuse"):
            raise fc.Fail("the warehouse is closed")
        with (FOLDER / "received.jsonl").open("a", encoding="utf-8") as out:
            for change in block.changes:
                out.write(json.dumps({"key": change.key, "op": change.op, "kind": block.kind}) + "\\n")
            if not block.changes:
                out.write(json.dumps({"key": "", "op": "none", "kind": block.kind}) + "\\n")
        return fc.Outcomes.all_applied(block)


orders = fc.Dataset("orders", source=MemorySource([], key="id"), key="id", change=fc.Full())
orders_flow = fc.Flow("orders-copy", orders, to=[Warehouse("warehouse")])


@orders_flow.route("warehouse").transform
def with_no_bad_order(change, ctx):
    if _switched("bad-order"):
        raise ValueError("an order that cannot be shaped")
    return change
"""

MOVES = "approval-rule.price-moves"


@pytest.fixture
def warehouse(store: Store, tenant: Context, record_package: Callable[[str], HostedCode], tmp_path: Path) -> Warehouse:
    folder = tmp_path / "warehouse"
    folder.mkdir()
    return Warehouse(store, tenant, record_package(DATASETS % {"folder": str(folder)}), folder)


@pytest.fixture
def host(warehouse: Warehouse) -> Iterator[Host]:
    started = start_host(warehouse.code)
    yield started
    started.close()


@pytest.fixture
def moves_over_half(warehouse: Warehouse, set_setting: Callable[..., None]) -> Warehouse:
    """The route, holding an amount that moves by more than half of what the warehouse has."""
    set_setting(warehouse.tenant, warehouse.entry("warehouse"), MOVES, "amount change > 50%")
    return warehouse


@dataclass(frozen=True)
class Key:
    key: str


def waiting(warehouse: Warehouse) -> list[str]:
    query = "SELECT key FROM fcon.waiting_record WHERE tenant_id = %(tenant_id)s AND state = 'waiting' ORDER BY key"
    return [each.key for each in warehouse.ledger.run(lambda tx: tx.fetch_all(Key, query))]


def test_what_a_rule_holds_waits_and_the_rest_is_written(moves_over_half: Warehouse, host: Host):
    small = moves_over_half.seal(1, amount=6)
    deliver(moves_over_half, moves_over_half.claimed(), host)

    large = moves_over_half.seal(1, 2, amount=60)
    task = moves_over_half.claimed()
    deliver(moves_over_half, task, host)

    assert [each["key"] for each in moves_over_half.received()] == ["1"]
    assert (waiting(moves_over_half), moves_over_half.state(small), moves_over_half.state(large)) == (
        ["1", "2"],
        "applied",
        "applied",
    )
    assert moves_over_half.task(task.id).state == "done"


def test_a_delivery_held_whole_ends_its_task_done(warehouse: Warehouse, host: Host, set_setting: Callable[..., None]):
    set_setting(warehouse.tenant, warehouse.entry("warehouse"), "approval", "every-delivery")
    delivery_id = warehouse.seal(1)
    task = warehouse.claimed()

    deliver(warehouse, task, host)

    assert (warehouse.state(delivery_id), warehouse.task(task.id).state) == ("held", "done")
    assert [each.state for each in warehouse.attempts(delivery_id)] == ["held"]
    assert warehouse.received() == []


def test_a_destination_that_cannot_be_read_is_tried_again(moves_over_half: Warehouse, host: Host):
    moves_over_half.switch("busy-reading")
    delivery_id = moves_over_half.seal(1, amount=60)
    task = moves_over_half.claimed()

    deliver(moves_over_half, task, host)

    assert (moves_over_half.task(task.id).state, waiting(moves_over_half)) == ("queued", [])
    assert moves_over_half.attempts(delivery_id)[0].error_message == "the warehouse is busy"


def test_a_host_that_crashes_as_it_is_asked_is_counted(moves_over_half: Warehouse, host: Host):
    moves_over_half.switch("crash-reading")
    moves_over_half.seal(1, amount=60)
    task = moves_over_half.claimed()

    deliver(moves_over_half, task, host)

    assert (moves_over_half.task(task.id).host_crash_count, host.is_spent) == (1, True)


def test_a_host_past_its_time_limit_as_it_is_asked_is_stopped(moves_over_half: Warehouse, host: Host):
    moves_over_half.switch("hang-reading")
    moves_over_half.seal(1, amount=60)
    task = moves_over_half.claimed()

    deliver(moves_over_half, task, host, block_time_limit_s=2.0)

    assert (moves_over_half.task(task.id).state, host.is_spent) == ("queued", True)


@pytest.mark.parametrize(("marker", "ends"), [("bad-order", ("applying", "queued")), ("refuse", ("failed", "failed"))])
def test_an_error_of_the_packages_code_ends_the_attempt_as_it_does_without_a_gate(
    moves_over_half: Warehouse, host: Host, marker: str, ends: tuple[str, str]
):
    moves_over_half.switch(marker)
    delivery_id = moves_over_half.seal(1, amount=5)
    task = moves_over_half.claimed()

    deliver(moves_over_half, task, host)

    assert (moves_over_half.state(delivery_id), moves_over_half.task(task.id).state) == ends


# Deliveries nothing judges, sent in one go.


def seal_all(warehouse: Warehouse, *ids: int) -> UUID:
    """Reads and seals these orders as all there are, a complete read; gives the route's newest delivery."""
    dataset = Dataset(warehouse.entry("orders"), "id", allows_empty=True)
    read = start_read(warehouse.store, warehouse.tenant, dataset, [{}])
    read.add([{"id": each, "amount": 5} for each in ids])
    read.delete_missing()  # all there are: what the read lacks is gone, said as `fcon data read` says it
    read.seal()
    return warehouse.ledger.deliveries()[-1]


def outcomes(warehouse: Warehouse, delivery_id: UUID) -> list[tuple[str, str]]:
    query = "SELECT data FROM fcon.delivery_answer WHERE tenant_id = %(tenant_id)s AND delivery_id = %(id)s"
    found = warehouse.ledger.run(lambda tx: tx.fetch_all(Data, query, {"id": delivery_id}))
    return [(each.fields["key"], each.fields["outcome"]) for block in found for each in decode_records(block.data)]


@dataclass(frozen=True)
class Data:
    data: bytes


def test_a_delete_the_destination_skips_is_recorded_as_skipped(warehouse: Warehouse, host: Host):
    seal_all(warehouse, 1, 2)
    deliver(warehouse, warehouse.claimed(), host)

    delivery_id = seal_all(warehouse, 1)
    deliver(warehouse, warehouse.claimed(), host)

    assert outcomes(warehouse, delivery_id) == [("2", "skipped")]


def test_a_slice_left_with_no_records_is_replaced_by_an_empty_block(warehouse: Warehouse, host: Host):
    warehouse.ledger.run(
        lambda tx: tx.execute(
            "UPDATE fcon.catalog_definition SET definition = definition || %(mode)s"
            " WHERE tenant_id = %(tenant_id)s AND entry_id = %(id)s",
            {"mode": Jsonb({"write_mode": "replace_slice"}), "id": warehouse.entry("warehouse")},
        )
    )
    seal_all(warehouse, 1)
    deliver(warehouse, warehouse.claimed(), host)

    seal_all(warehouse)
    deliver(warehouse, warehouse.claimed(), host)

    assert warehouse.received()[-1] == {"key": "", "op": "none", "kind": "complete"}
