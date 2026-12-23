"""The in-memory engine's delivery and its run (engine/delivering.py, engine/engine.py, engine/context.py).

Complete blocks, skipped deletes, the last try, unclassified errors, settings in `ctx`, connectors replaced by name.
"""

# pyarrow ships no type information, so pyright cannot follow its calls.
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false, reportAttributeAccessIssue=false

import logging
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc
import pytest

import fcon_sdk as fc
from fcon_sdk.connectors import Deletes
from fcon_sdk.declarations import Transform
from fcon_sdk.engine import ControlledClock, EngineSettings, MemoryEngine, RetryPolicy, RunResult
from fcon_sdk.engine.context import RunContext
from fcon_sdk.testing import Faults, MemoryDestination, MemorySource

START = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)


def _order(order_id: int, *, shop: int = 1, updated_at: int = 1) -> dict[str, object]:
    return {"order_id": order_id, "total": Decimal("12.00"), "updated_at": updated_at, "shop": shop}


def _source() -> MemorySource:
    return MemorySource([_order(1001), _order(1002)], key="order_id", cursor="updated_at")


def _flow(source: fc.Source, *to: fc.Route | fc.Destination, partition: fc.ByValue | None = None) -> fc.Flow:
    orders = fc.Dataset("orders", source=source, key="order_id", change=fc.Cursor("updated_at"), partition=partition)
    return fc.Flow("orders-sync", orders, to=list(to) or [MemoryDestination("dw")])


def _sent(result: RunResult, route: str = "dw") -> list[tuple[str, str]]:
    return [(change.op, change.key) for change in result.received(route)]


class KeepsDeletes(MemoryDestination):
    """A destination that never applies a delete."""

    deletes: Deletes = "skip"


class Slices(MemoryDestination):
    """A destination that replaces a slice whole, keeping each block it got."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.kinds: list[str] = []

    def write(self, ctx: fc.Context, block: fc.ChangeBlock) -> fc.Outcomes:
        self.kinds.append(block.kind)
        self.records.clear()  # the test's flow has one slice
        return super().write(ctx, block)


class CrmSettings(fc.Settings):
    """The settings of the test's CRM."""

    batch_size: int = 500


class Crm(MemoryDestination):
    """A destination that notes its batch size and the time it wrote."""

    settings = CrmSettings

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.seen: list[tuple[object, datetime]] = []

    def write(self, ctx: fc.Context, block: fc.ChangeBlock) -> fc.Outcomes:
        self.seen.append((getattr(ctx.settings, "batch_size", None), ctx.clock()))
        return super().write(ctx, block)


class Flaky(MemoryDestination):
    """A destination whose first write raises an error it does not classify."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.writes = 0

    def write(self, ctx: fc.Context, block: fc.ChangeBlock) -> fc.Outcomes:
        self.writes += 1
        if self.writes == 1:
            raise ConnectionResetError("the connection was reset")
        return super().write(ctx, block)


def test_a_replace_slice_route_gets_the_slices_complete_records_and_no_deletes() -> None:
    source, slices, engine = _source(), Slices("dw"), MemoryEngine(ControlledClock())
    flow = _flow(source, fc.Route(Slices("dw"), write_mode="replace_slice"))
    engine.run(flow, destinations={"dw": slices})
    source.put(_order(1001, updated_at=2) | {"total": Decimal("13.00")})
    source.delete("1002")
    result = engine.run(flow, destinations={"dw": slices})
    assert (_sent(result), slices.kinds) == ([("upsert", "1001")], ["complete", "complete"])


def test_a_replace_slice_route_gets_one_empty_block_when_its_slice_is_emptied() -> None:
    source = MemorySource([_order(1001)], key="order_id", cursor="updated_at")
    slices, engine = Slices("dw"), MemoryEngine(ControlledClock())
    flow = _flow(source, fc.Route(Slices("dw"), write_mode="replace_slice"))
    engine.run(flow, destinations={"dw": slices})
    source.delete("1001")
    engine.run(flow, destinations={"dw": slices})
    assert (slices.kinds, slices.records) == (["complete", "complete"], {})


def test_a_destination_that_skips_deletes_gets_none_and_the_ledger_says_so() -> None:
    source, dw, engine = _source(), KeepsDeletes("dw"), MemoryEngine(ControlledClock())
    flow = _flow(source, KeepsDeletes("dw"))
    engine.run(flow, destinations={"dw": dw})
    source.delete("1002")
    result = engine.run(flow, destinations={"dw": dw})
    assert _sent(result) == []
    assert [(each.key, each.status, each.reason) for each in result.ledger("dw")] == [
        ("1002", "skipped", "the destination skips deletes")
    ]


def test_a_destination_given_its_own_deletes_skips_them() -> None:
    source, dw, engine = _source(), MemoryDestination("dw"), MemoryEngine(ControlledClock())
    dw.deletes = "skip"
    engine.run(_flow(source, dw), destinations={"dw": dw})
    source.delete("1002")
    result = engine.run(_flow(source, dw), destinations={"dw": dw})
    assert _sent(result) == []


def test_a_local_run_takes_budgets_on_its_dataset_and_route_and_limits_nothing() -> None:
    source, dw = _source(), MemoryDestination("dw")
    orders = fc.Dataset("orders", source=source, key="order_id", change=fc.Cursor("updated_at"), budget="shop-api")
    flow = fc.Flow("orders-sync", orders, to=[fc.Route(dw, budget="dw-api")])

    result = MemoryEngine(ControlledClock()).run(flow, destinations={"dw": dw})

    assert _sent(result) == [("upsert", "1001"), ("upsert", "1002")]


def test_the_last_try_fails_the_delivery_and_says_how_many_tries() -> None:
    clock = ControlledClock(START)
    engine = MemoryEngine(clock, EngineSettings(retry=RetryPolicy(tries=3)))
    result = engine.run(_flow(_source()), destinations={"dw": MemoryDestination("dw", Faults(retries=5))})
    delivery = result.deliveries("dw")[0]
    assert (delivery.state, delivery.reason) == ("failed", "gave up after 3 tries: the destination asked to try again")
    assert clock.waited == timedelta(minutes=1 + 2)


def test_a_destinations_own_wait_is_capped() -> None:
    clock = ControlledClock(START)
    dw = MemoryDestination("dw", Faults(retries=1, retry_after=timedelta(days=1)))
    MemoryEngine(clock).run(_flow(_source()), destinations={"dw": dw})
    assert clock.waited == timedelta(hours=1)


def test_an_unclassified_error_is_tried_again_after_the_growing_wait() -> None:
    clock, flaky = ControlledClock(START), Flaky("dw")
    result = MemoryEngine(clock).run(_flow(_source()), destinations={"dw": flaky})
    assert _sent(result) == [("upsert", "1001"), ("upsert", "1002")]
    assert result.ledger("dw")[0].reason == "ConnectionResetError: the connection was reset"
    assert clock.waited == timedelta(minutes=1)


def test_a_connector_gets_its_settings_and_the_runs_clock() -> None:
    crm = Crm("crm")
    engine = MemoryEngine(ControlledClock(START), EngineSettings(values={"crm": {"batch_size": 50}}))
    engine.run(_flow(_source(), Crm("crm")), destinations={"crm": crm})
    assert crm.seen == [(50, START)]


def test_the_ledger_carries_the_engines_tenant() -> None:
    engine = MemoryEngine(ControlledClock(), EngineSettings(tenant="tenant-7"))
    result = engine.run(_flow(_source()))
    assert {each.tenant for each in result.ledger("dw")} == {"tenant-7"}
    assert engine.store.tenant == "tenant-7"


def test_an_engine_made_without_a_clock_runs_on_the_real_time() -> None:
    before = datetime.now(UTC)
    assert MemoryEngine().clock.now() >= before


def test_a_connector_for_a_dataset_or_a_route_the_flow_lacks_is_refused() -> None:
    engine, flow = MemoryEngine(ControlledClock()), _flow(_source())
    with pytest.raises(fc.FlowCodeError) as dataset:
        engine.run(flow, sources={"customers": _source()})
    with pytest.raises(fc.FlowCodeError) as route:
        engine.run(flow, destinations={"crm": MemoryDestination("crm")})
    assert (dataset.value.code, dataset.value.message) == (
        "no-such-dataset",
        "the flow has no dataset customers to give a source",
    )
    assert (route.value.code, route.value.fix) == ("no-such-route", "Use one of: dw.")


def test_each_route_has_its_own_result() -> None:
    flow = _flow(_source(), MemoryDestination("dw"), MemoryDestination("crm", Faults(fail="down")))
    result = MemoryEngine(ControlledClock()).run(flow)
    assert (len(_sent(result, "dw")), _sent(result, "crm"), _sent(result, "nowhere")) == (2, [], [])
    assert (result.holds("dw"), result.ledger("nowhere"), result.deliveries("nowhere")) == ([], [], [])


class NeedsToken(fc.Settings):
    """Settings with a secret that has no value."""

    token: fc.Secret = fc.Secret("crm_token")


class LockedCrm(MemoryDestination):
    """A destination whose settings need a secret."""

    settings = NeedsToken


def test_a_destinations_settings_error_stops_the_run_before_anything_is_read() -> None:
    source, dw, engine = _source(), MemoryDestination("dw"), MemoryEngine(ControlledClock())
    flow = _flow(source, LockedCrm("crm"), MemoryDestination("dw"))
    with pytest.raises(fc.FlowCodeError):
        engine.run(flow, destinations={"dw": dw})
    fixed = _flow(source, MemoryDestination("crm"), MemoryDestination("dw"))
    assert _sent(engine.run(fixed, destinations={"dw": dw})) == [("upsert", "1001"), ("upsert", "1002")]


# -- route transforms (spec route-transforms) ------------------------------------------------------


def _routes_with(transform: Transform) -> fc.Flow:
    flow = _flow(_source(), MemoryDestination("dw"), MemoryDestination("crm"))
    flow.route("crm").transform(transform)
    return flow


def _in_cents(change: fc.Change, ctx: fc.Context) -> fc.Change:
    return replace(change, record={**(change.record or {}), "total": 1200})


def _no_1002(change: fc.Change, ctx: fc.Context) -> object:
    return fc.Skip if change.key == "1002" else change


def _two_lines(change: fc.Change, ctx: fc.Context) -> list[fc.Change]:
    return [replace(change, record={"order_id": change.key, "line": line}) for line in (1, 2)]


class _KeepsDeleted(MemoryDestination):
    """A destination that takes no delete."""

    deletes = "skip"


def _delete_it(change: fc.Change, ctx: fc.Context) -> object:
    return fc.Delete()


def test_a_transforms_delete_is_not_sent_to_a_destination_that_skips_deletes() -> None:
    source, crm = _source(), _KeepsDeleted("crm")
    flow = _flow(source, crm)
    flow.route("crm").transform(_two_lines)
    engine = MemoryEngine(ControlledClock())
    engine.run(flow, sources={"orders": source})
    source.put(_order(1001, updated_at=2))
    flow = _flow(source, crm)
    flow.route("crm").transform(_delete_it)
    result = engine.run(flow, sources={"orders": source})
    assert result.received("crm") == []
    assert [(each.key, each.op, each.status) for each in result.ledger("crm")] == [("1001", "delete", "skipped")]


def test_a_routes_transform_shapes_what_that_route_takes_only() -> None:
    result = MemoryEngine(ControlledClock()).run(_routes_with(_in_cents))
    assert [each.record["total"] for each in result.received("crm") if each.record] == [1200, 1200]
    assert [each.record["total"] for each in result.received("dw") if each.record] == [Decimal("12.00")] * 2


def test_a_change_a_routes_transform_skips_is_not_sent() -> None:
    result = MemoryEngine(ControlledClock()).run(_routes_with(_no_1002))
    assert (_sent(result, "crm"), [each.key for each in result.ledger("crm")]) == ([("upsert", "1001")], ["1001"])


def test_each_piece_of_a_split_gets_its_own_outcome_and_destination_id() -> None:
    engine = MemoryEngine(ControlledClock())
    result = engine.run(_routes_with(_two_lines))
    ledger = [(each.change_id, each.status, each.dest_id) for each in result.ledger("crm")]
    assert ledger == [(f"{key}#{n}", "applied", f"{key}#{n}") for key in ("1001", "1002") for n in (0, 1)]
    assert engine.store.pieces(("orders-sync", "crm"), "1001") == {"1001#0": "1001#0", "1001#1": "1001#1"}


def _crm_key(change: fc.Change, ctx: fc.Context) -> fc.Change:
    record = change.record or {}
    return replace(change, record={**record, "crm_key": f"{record['shop']}-{record['order_id']}"})


def _no_deletes(change: fc.Change, ctx: fc.Context) -> object:
    return fc.Skip if change.op == "delete" else change


def _split_deletes_too(change: fc.Change, ctx: fc.Context) -> list[fc.Change]:
    return [change, change]


def _run_then_delete_1001(transform: Transform) -> RunResult:
    """Runs a flow whose "crm" route has the transform, then deletes order 1001 at the source and runs it again."""
    source = _source()
    flow = _routes_with(transform)
    engine = MemoryEngine(ControlledClock())
    engine.run(flow, sources={"orders": source})
    source.delete("1001")
    return engine.run(flow, sources={"orders": source})


def test_a_piece_the_record_no_longer_makes_is_kept() -> None:
    source = _source()
    engine = MemoryEngine(ControlledClock())
    engine.run(_routes_with(_two_lines), sources={"orders": source})
    source.put(_order(1001, updated_at=2))
    result = engine.run(_routes_with(_in_cents), sources={"orders": source})
    assert [(each.op, each.change_id) for each in result.received("crm")] == [("upsert", "1001#0")]


def test_a_delete_reaches_a_routes_transform_with_the_keys_last_content() -> None:
    result = _run_then_delete_1001(_crm_key)
    assert [(each.op, (each.record or {}).get("crm_key")) for each in result.received("crm")] == [("delete", "1-1001")]


def test_a_delete_a_routes_transform_skips_is_not_sent() -> None:
    assert _sent(_run_then_delete_1001(_no_deletes), "crm") == []


def test_a_routes_transform_that_splits_a_delete_fails_the_delivery() -> None:
    result = _run_then_delete_1001(_split_deletes_too)
    assert "a delete cannot be split" in (result.deliveries("crm")[-1].reason or "")


def _rows_in_block(table: Any, ctx: fc.Context) -> Any:
    return table.append_column("rows", pa.array([table.num_rows] * table.num_rows))


def _without_key(table: Any, ctx: fc.Context) -> Any:
    return table.drop(["order_id"])


def test_a_routes_table_transform_gets_the_blocks_pieces_at_once() -> None:
    flow = _routes_with(_two_lines)
    flow.route("crm").transform_table(_rows_in_block)
    received = MemoryEngine(ControlledClock()).run(flow).received("crm")
    assert [(each.change_id, (each.record or {})["rows"]) for each in received] == [
        (f"{key}#{n}", 4) for key in ("1001", "1002") for n in (0, 1)
    ]


def test_a_routes_table_transform_without_the_key_fails_the_delivery() -> None:
    flow = _flow(_source(), MemoryDestination("crm"))
    flow.route("crm").transform_table(_without_key)
    result = MemoryEngine(ControlledClock()).run(flow)
    assert "a table without order_id" in (result.deliveries("crm")[-1].reason or "")


def _first_lines_only(table: Any, ctx: fc.Context) -> Any:
    return table.filter(pc.equal(table["line"], 1))


def test_a_piece_a_table_transform_no_longer_makes_is_kept() -> None:
    source = _source()
    engine = MemoryEngine(ControlledClock())
    engine.run(_routes_with(_two_lines), sources={"orders": source})
    source.put(_order(1001, updated_at=2))
    flow = _routes_with(_two_lines)
    flow.route("crm").transform_table(_first_lines_only)
    result = engine.run(flow, sources={"orders": source})
    assert [(each.op, each.change_id) for each in result.received("crm")] == [("upsert", "1001#0")]


# -- lookups (spec route-transforms, design decision 5) ---------------------------------------------

CUSTOMERS: dict[str, dict[str, Mapping[str, object]]] = {"customers": {"1": {"customer_id": 1, "name": "Ada"}}}


def _with_customer_name(change: fc.Change, ctx: RunContext) -> fc.Change:
    record = change.record or {}
    customer = ctx.lookup("customers").get(str(record["shop"])) or {}
    return replace(change, record={**record, "customer_name": customer.get("name")})


def _names(result: RunResult) -> list[object]:
    return [(each.record or {}).get("customer_name") for each in result.received("crm")]


def test_a_routes_transform_looks_up_a_dataset_given_to_the_run() -> None:
    result = MemoryEngine(ControlledClock()).run(_routes_with(_with_customer_name), lookups=CUSTOMERS)
    assert _names(result) == ["Ada", "Ada"]


def test_a_lookup_reads_the_datasets_as_they_were_when_the_run_started() -> None:
    given = {"customers": {"1": {"customer_id": 1, "name": "Ada"}}}

    def renames_then_looks_up(change: fc.Change, ctx: RunContext) -> fc.Change:
        given["customers"]["1"] = {"customer_id": 1, "name": "Ada Lovelace"}
        return _with_customer_name(change, ctx)

    result = MemoryEngine(ControlledClock()).run(_routes_with(renames_then_looks_up), lookups=given)
    assert _names(result) == ["Ada", "Ada"]


def test_a_lookup_gives_none_for_a_key_the_dataset_does_not_have() -> None:
    customers = RunContext(None, logging.getLogger("fcon.test"), ControlledClock()).looking_up(CUSTOMERS)
    assert customers.lookup("customers").get_many(["1", "2"]) == {"1": CUSTOMERS["customers"]["1"], "2": None}


def test_a_lookup_of_a_dataset_not_given_to_the_run_names_it() -> None:
    ctx = RunContext(None, logging.getLogger("fcon.test"), ControlledClock())
    with pytest.raises(KeyError, match="no dataset customers to look up"):
        ctx.lookup("customers")
