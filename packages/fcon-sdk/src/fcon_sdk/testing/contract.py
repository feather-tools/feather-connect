"""The shared contract scenarios: what every engine must do with a flow, run against the in-memory and the Postgres engine (#49 point 6).

Each scenario is a function taking an `EngineFactory` (a clock in, an engine out) and raising
`ContractBroken` with what differed. `CONTRACT_SCENARIOS` lists them, for
`pytest.mark.parametrize`: the flow library's tests run them against `MemoryEngine`, and issue 54
runs the same list against the Postgres engine's adapter, which has the same `run` and gives the
same `RunResult`; a difference fails the build. They use the kit's memory connectors, two orders
(1001 and 1002) and one warehouse route, "dw" (design decision 3); the route transform scenarios
split each order into one line per `lines` (route-transforms, design decision 2). Budgets and
leases are not here: the in-memory engine has none (#49 round 3).

What an adapter of another engine must also do: wait on the `ControlledClock` it is given (the
scenarios read `clock.waited`); finish a delivery's retries and crashes inside one `run`; count
the ledger's `attempt` per delivery; and list a route's deliveries oldest first, history included.
"""

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Protocol

from fcon_sdk.change_detection import ChangeDetection, Cursor, Full
from fcon_sdk.changes import Block, Change, ChangeBlock, Outcomes, Record
from fcon_sdk.connectors import Context, Destination, Source
from fcon_sdk.declarations import Dataset, Flow, Route
from fcon_sdk.engine.clock import ControlledClock
from fcon_sdk.engine.context import Killed
from fcon_sdk.engine.results import RunResult, SetAside
from fcon_sdk.partitioning import ByValue
from fcon_sdk.testing.memory import (
    Faults,
    MemoryDestination,
    MemorySource,
    RecordingDestination,
    SearchFirstDestination,
)
from fcon_sdk.values import Delete, Partition, Position, Skip, SkipType


class Engine(Protocol):
    """What a scenario needs of an engine: one run of a flow, its connectors replaced by name, giving its result."""

    def run(
        self,
        flow: Flow,
        *,
        sources: Mapping[str, Source] | None = None,
        destinations: Mapping[str, Destination] | None = None,
    ) -> RunResult:
        """Runs the flow once."""
        ...


type EngineFactory = Callable[[ControlledClock], Engine]
"""Makes a new, empty engine that runs on the given clock."""


class ContractBroken(AssertionError):
    """An engine did not do what the contract says; the message says what was expected and what happened."""


def _expect(what: str, actual: object, expected: object) -> None:
    """Raises `ContractBroken` unless `actual` is `expected`."""
    if actual != expected:
        raise ContractBroken(f"{what}: expected {expected!r}, got {actual!r}")


def _order(order_id: int, *, total: str = "12.00", updated_at: int = 1, shop: int = 1) -> Record:
    """An order as the scenarios' source holds it."""
    return {"order_id": order_id, "total": Decimal(total), "updated_at": updated_at, "shop": shop}


def _flow(
    source: Source,
    change: ChangeDetection | None = None,
    *,
    partition: ByValue | None = None,
    shape: Mapping[str, object] | None = None,
) -> Flow:
    """The flow "orders-sync": the dataset "orders" keyed by its order id, sent to the route "dw"."""
    orders = Dataset(
        "orders", source=source, key="order_id", change=change or Cursor("updated_at"), partition=partition, shape=shape
    )
    return Flow("orders-sync", orders, to=[MemoryDestination("dw")])


def _source(*orders: Record) -> MemorySource:
    """A memory source of the orders, by order id, read from its position by `updated_at`."""
    return MemorySource(orders or (_order(1001), _order(1002)), key="order_id", cursor="updated_at")


def _whole(*orders: Record) -> MemorySource:
    """A memory source of the orders, read whole each time."""
    return MemorySource(orders or (_order(1001), _order(1002)), key="order_id")


def _sent(result: RunResult) -> list[tuple[str, str]]:
    """What "dw" took in the run, as (operation, key) pairs in the order sent."""
    return [(change.op, change.key) for change in result.received("dw")]


def new_records_are_sent(make: EngineFactory) -> None:
    """Both orders of a first run are added and sent."""
    source, dw = _source(), MemoryDestination("dw")
    result = make(ControlledClock()).run(_flow(source), destinations={"dw": dw})
    _expect("what dw took", _sent(result), [("upsert", "1001"), ("upsert", "1002")])
    _expect("orders added", result.counts.added, 2)
    _expect("orders at dw", sorted(dw.records), ["1001#0", "1002#0"])


def only_changes_are_sent_again(make: EngineFactory) -> None:
    """A second run sends the order that changed and leaves out the one that did not."""
    source, dw = _source(), MemoryDestination("dw")
    flow, engine = _flow(source), make(ControlledClock())
    engine.run(flow, destinations={"dw": dw})
    source.put(_order(1002, total="15.00", updated_at=2))
    result = engine.run(flow, destinations={"dw": dw})
    _expect("what dw took the second time", _sent(result), [("upsert", "1002")])
    _expect("unchanged and changed", (result.counts.unchanged, result.counts.changed), (1, 1))


def a_source_delete_is_sent(make: EngineFactory) -> None:
    """An order the source reports deleted is sent as a delete."""
    source, dw = _source(), MemoryDestination("dw")
    flow, engine = _flow(source), make(ControlledClock())
    engine.run(flow, destinations={"dw": dw})
    source.delete("1002")
    result = engine.run(flow, destinations={"dw": dw})
    _expect("what dw took", _sent(result), [("delete", "1002")])
    _expect("orders at dw", sorted(dw.records), ["1001#0"])


def a_full_read_deletes_what_it_no_longer_finds(make: EngineFactory) -> None:
    """A complete read that no longer finds an order sends its delete, within the dataset's cap."""
    source, dw = _whole(), MemoryDestination("dw")
    flow, engine = _flow(source, Full(delete_cap=0.5)), make(ControlledClock())
    engine.run(flow, destinations={"dw": dw})
    source.remove("1002")
    result = engine.run(flow, destinations={"dw": dw})
    _expect("what dw took", _sent(result), [("delete", "1002")])
    _expect("orders deleted", result.counts.deleted, 1)


def too_many_deletes_are_held(make: EngineFactory) -> None:
    """Deletes above the cap wait for approval, once, and nothing is sent."""
    source, dw = _whole(), MemoryDestination("dw")
    flow, engine = _flow(source, Full()), make(ControlledClock())
    engine.run(flow, destinations={"dw": dw})
    source.remove("1002")
    engine.run(flow, destinations={"dw": dw})
    result = engine.run(flow, destinations={"dw": dw})
    _expect("what dw took", _sent(result), [])
    _expect(
        "the holds' keys and operations", [(hold.key, hold.op) for hold in result.holds("dw")], [("1002", "delete")]
    )


def a_record_moving_slices_is_one_change(make: EngineFactory) -> None:
    """An order that moves to another slice is one upsert in its new slice, with no delete."""
    source, dw = _source(), MemoryDestination("dw")
    flow, engine = _flow(source, partition=ByValue("shop")), make(ControlledClock())
    engine.run(flow, destinations={"dw": dw})
    source.put(_order(1001, shop=2, updated_at=2))
    result = engine.run(flow, destinations={"dw": dw})
    _expect("what dw took", _sent(result), [("upsert", "1001")])
    _expect("the new delivery's slice", result.deliveries("dw")[-1].partition_key, '{"shop":2}')


class _SliceReplacer(MemoryDestination):
    """A destination that replaces a slice whole with each complete block, keeping the keys by slice."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.slices: dict[str, list[str]] = {}

    def write(self, ctx: Context, block: ChangeBlock) -> Outcomes:
        """Replaces the block's slice with its records."""
        self.slices[str(block.partition.values)] = [change.key for change in block.changes]
        return super().write(ctx, block)


def a_record_moving_slices_leaves_its_old_slice(make: EngineFactory) -> None:
    """On a route that replaces slices whole, an order that moved is gone from its old slice."""
    source, dw = _source(), _SliceReplacer("dw")
    orders = Dataset("orders", source=source, key="order_id", change=Cursor("updated_at"), partition=ByValue("shop"))
    flow = Flow("orders-sync", orders, to=[Route(_SliceReplacer("dw"), write_mode="replace_slice")])
    engine = make(ControlledClock())
    engine.run(flow, destinations={"dw": dw})
    source.put(_order(1001, shop=2, updated_at=2))
    engine.run(flow, destinations={"dw": dw})
    _expect("the slices at dw", dw.slices, {"{'shop': 1}": ["1002"], "{'shop': 2}": ["1001"]})


def versions_wait_behind_a_failed_one(make: EngineFactory) -> None:
    """A slice's later version waits behind its failed one; another slice goes on."""
    source = _source(_order(1001, shop=1), _order(1002, shop=2))
    dw = MemoryDestination("dw", Faults(fail="the table is locked", failures=1))
    flow, engine = _flow(source, partition=ByValue("shop")), make(ControlledClock())
    engine.run(flow, destinations={"dw": dw})
    source.put(_order(1001, shop=1, total="13.00", updated_at=2), _order(1002, shop=2, total="14.00", updated_at=2))
    result = engine.run(flow, destinations={"dw": dw})
    _expect("what dw took the second time", _sent(result), [("upsert", "1002")])
    states = [(each.partition_key, each.version_no, each.state) for each in result.deliveries("dw")]
    expected = [
        ('{"shop":1}', 1, "failed"),
        ('{"shop":2}', 1, "applied"),
        ('{"shop":1}', 2, "waiting"),
        ('{"shop":2}', 2, "applied"),
    ]
    _expect("the deliveries", states, expected)


def a_retry_sends_the_same_keys(make: EngineFactory) -> None:
    """After `Retry`, the block goes again with the same idempotency keys, marked maybe sent, after the first wait."""
    clock = ControlledClock()
    dw = MemoryDestination("dw", Faults(retries=1))
    result = make(clock).run(_flow(_source()), destinations={"dw": dw})
    sends = [
        (each.attempt, each.idem_key, each.maybe_sent, each.status)
        for each in result.ledger("dw")
        if each.key == "1001"
    ]
    _expect(
        "attempts of 1001",
        [(attempt, sent, status) for attempt, _, sent, status in sends],
        [(1, False, "unanswered"), (2, True, "applied")],
    )
    _expect("one idempotency key", len({key for _, key, _, _ in sends}), 1)
    _expect("the wait", clock.waited, timedelta(minutes=1))


def a_destination_wait_is_honoured(make: EngineFactory) -> None:
    """A destination's own wait is waited on the clock, each time it asks."""
    clock = ControlledClock()
    dw = MemoryDestination("dw", Faults(retries=2, retry_after=timedelta(minutes=5)))
    result = make(clock).run(_flow(_source()), destinations={"dw": dw})
    _expect("the wait", clock.waited, timedelta(minutes=10))
    _expect("what dw took", _sent(result), [("upsert", "1001"), ("upsert", "1002")])


def refused_records_are_set_aside(make: EngineFactory) -> None:
    """A refused order is set aside on the route with the destination's reason; the other is applied."""
    dw = MemoryDestination("dw", Faults(refuse={"1002": "the total is negative"}))
    result = make(ControlledClock()).run(_flow(_source()), destinations={"dw": dw})
    _expect("what dw took", _sent(result), [("upsert", "1001")])
    _expect("set aside", result.set_aside("dw"), [SetAside("1002", "the total is negative", "dw")])


def invalid_records_are_set_aside_before_sealing(make: EngineFactory) -> None:
    """An order that does not fit the shape is set aside when read, for every route, and never sent."""
    source = _source(_order(1001), {"order_id": 1002, "updated_at": 1, "shop": 1})
    flow = _flow(source, shape={"order_id": int, "total": Decimal})
    result = make(ControlledClock()).run(flow, destinations={"dw": MemoryDestination("dw")})
    _expect("what dw took", _sent(result), [("upsert", "1001")])
    _expect("set aside", result.set_aside("dw"), [SetAside("1002", "total is missing")])


def a_missing_outcome_is_a_retry(make: EngineFactory) -> None:
    """A write that leaves a change without an outcome is tried again, the whole block."""
    dw = MemoryDestination("dw", Faults(unanswered=1))
    result = make(ControlledClock()).run(_flow(_source()), destinations={"dw": dw})
    statuses = [(each.attempt, each.key, each.status) for each in result.ledger("dw")]
    expected = [(1, "1001", "unanswered"), (1, "1002", "unanswered"), (2, "1001", "applied"), (2, "1002", "applied")]
    _expect("the ledger", statuses, expected)


def a_lasting_error_fails_the_delivery(make: EngineFactory) -> None:
    """`Fail` fails the delivery at once, with its reason; nothing is taken."""
    clock = ControlledClock()
    dw = MemoryDestination("dw", Faults(fail="the table is missing"))
    result = make(clock).run(_flow(_source()), destinations={"dw": dw})
    delivery = result.deliveries("dw")[0]
    _expect("the delivery", (delivery.state, delivery.reason), ("failed", "the table is missing"))
    _expect("what dw took", _sent(result), [])
    _expect("the wait", clock.waited, timedelta(0))


class _BrokenDestination(MemoryDestination):
    """A destination with a bug: it looks up a field no record has."""

    def write(self, ctx: Context, block: ChangeBlock) -> Outcomes:
        """Looks up a column it never made: a `KeyError`, as a programming error raises."""
        columns: dict[str, str] = {}
        return Outcomes.all_applied(block) if columns["no-such-field"] else Outcomes()


def a_programming_error_fails_at_once(make: EngineFactory) -> None:
    """A programming error in `write` fails the delivery at once, with its traceback, spending no wait."""
    clock = ControlledClock()
    result = make(clock).run(_flow(_source()), destinations={"dw": _BrokenDestination("dw")})
    delivery = result.deliveries("dw")[0]
    _expect("the delivery's state", delivery.state, "failed")
    _expect("the traceback names the error", "KeyError: 'no-such-field'" in (delivery.reason or ""), True)
    _expect("the wait", clock.waited, timedelta(0))


def find_is_asked_after_a_crash(make: EngineFactory) -> None:
    """After a crash mid-write, a search-first destination is asked about each change first; nothing is sent twice."""
    clock = ControlledClock()
    dw = SearchFirstDestination("dw", Faults(crashes=1, written_first=1))
    result = make(clock).run(_flow(_source()), destinations={"dw": dw})
    _expect("what find was asked", dw.found, ["1001#0", "1002#0"])
    found = [(each.key, each.found) for each in result.ledger("dw") if each.attempt == 2]
    _expect("the second attempt", found, [("1001", True), ("1002", False)])
    _expect("the wait, a crash spending no try", clock.waited, timedelta(0))


def a_retry_after_a_partial_write_leaves_no_duplicate(make: EngineFactory) -> None:
    """A destination that wrote part of a block and asked to try again gets the same keys, so it applies each order once."""
    dw = RecordingDestination("dw", Faults(retries=1, written_first=1))
    result = make(ControlledClock()).run(_flow(_source()), destinations={"dw": dw})
    second = [(each.key, each.status) for each in result.ledger("dw") if each.attempt == 2]
    _expect("the second attempt", second, [("1001", "already_current"), ("1002", "applied")])
    _expect("orders at dw", sorted(dw.records), ["1001#0", "1002#0"])


def three_crashes_fail_the_delivery(make: EngineFactory) -> None:
    """A delivery whose destination crashes three times fails, having spent no try and no wait."""
    clock = ControlledClock()
    dw = MemoryDestination("dw", Faults(crashes=3))
    result = make(clock).run(_flow(_source()), destinations={"dw": dw})
    _expect("the delivery's state", result.deliveries("dw")[0].state, "failed")
    _expect("the wait", clock.waited, timedelta(0))


class _CrashingSource(MemorySource):
    """A memory source that crashes after its first block, the first time it is read, and keeps the positions it was given."""

    def __init__(self, records: Sequence[Record]) -> None:
        super().__init__(list(records), key="order_id", cursor="updated_at", block_size=1)
        self.asked: list[Position | None] = []

    def read(self, ctx: Context, pos: Position | None, partition: Partition | None = None) -> Iterator[Block]:
        """Yields the first block, then crashes, on the first read; reads as usual after that."""
        self.asked.append(pos)
        blocks = super().read(ctx, pos, partition)
        yield next(blocks)
        if len(self.asked) == 1:
            raise Killed
        yield from blocks


def the_read_resumes_after_a_crash(make: EngineFactory) -> None:
    """A read that crashed seals nothing; the next run resumes it from its last block's cursor and sends both orders."""
    source = _CrashingSource([_order(1001, updated_at=1), _order(1002, updated_at=2)])
    flow, engine, dw = _flow(source), make(ControlledClock()), MemoryDestination("dw")
    first = engine.run(flow, destinations={"dw": dw})
    _expect("the first run sent", _sent(first), [])
    _expect("the first run failed its read", first.read_failure is not None, True)
    second = engine.run(flow, destinations={"dw": dw})
    _expect("the positions the source was given", source.asked, [None, 1])
    _expect("the second run sent", _sent(second), [("upsert", "1001"), ("upsert", "1002")])


def _lines(order_id: int, lines: int, *, updated_at: int = 1) -> Record:
    """An order of that many lines, for the route transform scenarios."""
    return {**_order(order_id, updated_at=updated_at), "lines": lines}


def _per_line(change: Change, ctx: Context) -> list[Change] | Change:
    """A route transform: one piece per line of an order (its `lines` count, one if it has none); a delete as it came."""
    if change.op == "delete":
        return change
    record = change.record or {}
    lines = record.get("lines", 1)
    return [replace(change, record={**record, "line": line}) for line in range(1, int(str(lines)) + 1)]


def _per_line_keeping_deletes(change: Change, ctx: Context) -> list[Change] | Change | SkipType:
    """`_per_line`, for a route that keeps history: a delete is skipped."""
    return Skip if change.op == "delete" else _per_line(change, ctx)


def _split_flow(source: Source, transform: Callable[[Change, Context], object] = _per_line) -> Flow:
    """`_flow` with the transform on its route "dw"."""
    flow = _flow(source)
    flow.route("dw").transform(transform)
    return flow


def _pieces_sent(result: RunResult) -> list[tuple[str, str]]:
    """What "dw" took in the run, as (operation, change id) pairs in the order sent."""
    return [(change.op, change.change_id) for change in result.received("dw")]


def a_route_transform_splits_a_record(make: EngineFactory) -> None:
    """A route transform that returns a list sends each piece under its own change id, applied on its own."""
    dw = MemoryDestination("dw")
    result = make(ControlledClock()).run(_split_flow(_source(_lines(1001, 2))), destinations={"dw": dw})
    _expect("what dw took", _pieces_sent(result), [("upsert", "1001#0"), ("upsert", "1001#1")])
    _expect(
        "the ledger",
        [(each.change_id, each.status) for each in result.ledger("dw")],
        [
            ("1001#0", "applied"),
            ("1001#1", "applied"),
        ],
    )


def a_piece_that_disappears_is_kept(make: EngineFactory) -> None:
    """A piece the record no longer makes gets no delete and stays; a later source delete still deletes it."""
    source, dw = _source(_lines(1001, 2)), MemoryDestination("dw")
    flow, engine = _split_flow(source), make(ControlledClock())
    engine.run(flow, destinations={"dw": dw})
    source.put(_lines(1001, 1, updated_at=2))
    result = engine.run(flow, destinations={"dw": dw})
    _expect("what dw took the second time", _pieces_sent(result), [("upsert", "1001#0")])
    _expect("orders at dw", sorted(dw.records), ["1001#0", "1001#1"])
    source.delete("1001")
    result = engine.run(flow, destinations={"dw": dw})
    _expect("what dw took after the delete", _pieces_sent(result), [("delete", "1001#0"), ("delete", "1001#1")])


def _per_line_deleting_cancelled(change: Change, ctx: Context) -> object:
    """`_per_line`, deleting a cancelled order at the destination with `Delete()`."""
    return Delete() if (change.record or {}).get("cancelled") else _per_line(change, ctx)


def a_transforms_delete_deletes_every_piece(make: EngineFactory) -> None:
    """A route transform's `Delete()` for a record sent in pieces is one delete per stored piece."""
    source, dw = _source(_lines(1001, 2)), MemoryDestination("dw")
    flow, engine = _split_flow(source, _per_line_deleting_cancelled), make(ControlledClock())
    engine.run(flow, destinations={"dw": dw})
    source.put({**_lines(1001, 2, updated_at=2), "cancelled": True})
    result = engine.run(flow, destinations={"dw": dw})
    _expect("what dw took", _pieces_sent(result), [("delete", "1001#0"), ("delete", "1001#1")])
    _expect("orders at dw", sorted(dw.records), [])


def a_delete_of_a_split_key_deletes_every_piece(make: EngineFactory) -> None:
    """A source delete of a key sent in pieces is one delete per stored piece."""
    source, dw = _source(_lines(1001, 2), _order(1002)), MemoryDestination("dw")
    flow, engine = _split_flow(source), make(ControlledClock())
    engine.run(flow, destinations={"dw": dw})
    source.delete("1001")
    result = engine.run(flow, destinations={"dw": dw})
    _expect("what dw took", _pieces_sent(result), [("delete", "1001#0"), ("delete", "1001#1")])
    _expect("orders at dw", sorted(dw.records), ["1002#0"])


def a_skipped_delete_sends_nothing(make: EngineFactory) -> None:
    """A delete the route transform skips sends none of the key's pieces, which stay at the destination."""
    source, dw = _source(_lines(1001, 2)), MemoryDestination("dw")
    flow, engine = _split_flow(source, _per_line_keeping_deletes), make(ControlledClock())
    engine.run(flow, destinations={"dw": dw})
    source.delete("1001")
    result = engine.run(flow, destinations={"dw": dw})
    _expect("what dw took", _pieces_sent(result), [])
    _expect("orders at dw", sorted(dw.records), ["1001#0", "1001#1"])


CONTRACT_SCENARIOS: tuple[Callable[[EngineFactory], None], ...] = (
    new_records_are_sent,
    only_changes_are_sent_again,
    a_source_delete_is_sent,
    a_full_read_deletes_what_it_no_longer_finds,
    too_many_deletes_are_held,
    a_record_moving_slices_is_one_change,
    a_record_moving_slices_leaves_its_old_slice,
    versions_wait_behind_a_failed_one,
    a_retry_sends_the_same_keys,
    a_destination_wait_is_honoured,
    refused_records_are_set_aside,
    invalid_records_are_set_aside_before_sealing,
    a_missing_outcome_is_a_retry,
    a_lasting_error_fails_the_delivery,
    a_programming_error_fails_at_once,
    find_is_asked_after_a_crash,
    a_retry_after_a_partial_write_leaves_no_duplicate,
    three_crashes_fail_the_delivery,
    the_read_resumes_after_a_crash,
    a_route_transform_splits_a_record,
    a_piece_that_disappears_is_kept,
    a_transforms_delete_deletes_every_piece,
    a_delete_of_a_split_key_deletes_every_piece,
    a_skipped_delete_sends_nothing,
)
"""Every contract scenario, in the order a person meets them."""
