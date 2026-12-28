"""The in-memory engine's read and seal (engine/reading.py, engine/sealing.py): slices, incomplete reads, transforms, failures, deletes."""

from collections.abc import Callable, Iterator, Mapping, Sequence
from decimal import Decimal

import pytest

import fcon_sdk as fc
from fcon_sdk.engine import ControlledClock, Killed, MemoryEngine, RunResult, SetAside
from fcon_sdk.engine.context import RunContext
from fcon_sdk.testing import FetchingMemorySource, MemoryDestination, MemorySource


def _order(order_id: int, *, shop: int = 1, updated_at: int = 1) -> dict[str, object]:
    return {"order_id": order_id, "total": Decimal("12.00"), "updated_at": updated_at, "shop": shop}


def _flow(source: fc.Source, change: object = None, **dataset: object) -> fc.Flow:
    orders = fc.Dataset("orders", source=source, key="order_id", change=change or fc.Cursor("updated_at"), **dataset)  # pyright: ignore[reportArgumentType]
    return fc.Flow("orders-sync", orders, to=[MemoryDestination("dw")])


def _sent(result: RunResult) -> list[tuple[str, str]]:
    return [(change.op, change.key) for change in result.received("dw")]


class ShopSlices(fc.Source):
    """A source that splits a full read by shop, one slice per shop."""

    def __init__(self) -> None:
        self.by_shop: dict[int, list[dict[str, object]]] = {1: [_order(1001, shop=1)], 2: [_order(1002, shop=2)]}

    def partitions(self, ctx: fc.Context) -> list[fc.Partition]:
        return [fc.Partition({"shop": shop}) for shop in self.by_shop]

    def read(
        self, ctx: fc.Context, pos: fc.Position | None, partition: fc.Partition | None = None
    ) -> Iterator[fc.Block]:
        assert partition is not None
        yield fc.Block(self.by_shop[int(str(partition.values["shop"]))], last=True)

    def fetch(self, ctx: fc.Context, keys: Sequence[str]) -> Iterator[fc.Block]:
        held = {str(each["order_id"]): each for orders in self.by_shop.values() for each in orders}
        yield fc.Block(
            [held[key] for key in keys if key in held], deletes=[fc.Deleted(key) for key in keys if key not in held]
        )


class CrashesInShopTwo(ShopSlices):
    """A source split by shop that crashes in shop 2 the first time, noting the slices it reads."""

    def __init__(self) -> None:
        super().__init__()
        self.read_slices: list[object] = []

    def read(
        self, ctx: fc.Context, pos: fc.Position | None, partition: fc.Partition | None = None
    ) -> Iterator[fc.Block]:
        assert partition is not None
        self.read_slices.append(partition.values["shop"])
        if self.read_slices == [1, 2]:
            raise Killed
        yield from super().read(ctx, pos, partition)


class NeverLast(fc.Source):
    """A source whose read is one block, which ends it without saying it is the last unless `last` says so."""

    def __init__(self, *orders: dict[str, object], last: bool = False) -> None:
        self.orders = list(orders)
        self.last = last
        self.deletes: list[fc.Deleted] = []

    def read(
        self, ctx: fc.Context, pos: fc.Position | None, partition: fc.Partition | None = None
    ) -> Iterator[fc.Block]:
        yield fc.Block(self.orders, deletes=self.deletes, last=self.last)


class FailsOnce(MemorySource):
    """A memory source whose first read raises an error after its first block."""

    def __init__(self) -> None:
        super().__init__([_order(1001), _order(1002, updated_at=2)], key="order_id", cursor="updated_at", block_size=1)
        self.reads = 0

    def read(
        self, ctx: fc.Context, pos: fc.Position | None, partition: fc.Partition | None = None
    ) -> Iterator[fc.Block]:
        self.reads += 1
        blocks = super().read(ctx, pos, partition)
        yield next(blocks)
        if self.reads == 1:
            raise ConnectionError("the shop's database went away")
        yield from blocks


def test_a_full_read_split_by_the_sources_slices_reads_each_and_deletes_within_them() -> None:
    source, dw, engine = ShopSlices(), MemoryDestination("dw"), MemoryEngine(ControlledClock())
    flow = _flow(source, fc.Full(delete_cap=0.5), partition=fc.ByValue("shop"), allow_empty=True)
    assert _sent(engine.run(flow, destinations={"dw": dw})) == [("upsert", "1001"), ("upsert", "1002")]
    source.by_shop[2] = []
    assert _sent(engine.run(flow, destinations={"dw": dw})) == [("delete", "1002")]


class ListsSome(FetchingMemorySource):
    """A memory source whose list leaves out the keys it names, which it still fetches."""

    def __init__(self, *orders: dict[str, object]) -> None:
        super().__init__(orders, key="order_id")
        self.unlisted: set[str] = set()

    def read(
        self, ctx: fc.Context, pos: fc.Position | None, partition: fc.Partition | None = None
    ) -> Iterator[fc.Block]:
        yield fc.Block([each for key, each in self.records.items() if key not in self.unlisted], last=True)


class SaysNothing(MemorySource):
    """A memory source that fetches, and says nothing of any key it is asked for."""

    def fetch(self, ctx: fc.Context, keys: Sequence[str]) -> Iterator[fc.Block]:
        yield fc.Block(last=True)


def test_a_record_a_complete_read_lacked_whose_source_cannot_fetch_it_is_kept() -> None:
    source, engine = MemorySource([_order(1001), _order(1002)], key="order_id"), MemoryEngine(ControlledClock())
    flow = _flow(source, fc.Full(delete_cap=1))
    engine.run(flow)
    source.remove("1002")
    assert engine.run(flow).counts.deleted == 0


def test_a_record_a_complete_read_lacked_that_its_source_says_nothing_of_is_kept() -> None:
    source, engine = SaysNothing([_order(1001), _order(1002)], key="order_id"), MemoryEngine(ControlledClock())
    flow = _flow(source, fc.Full(delete_cap=1))
    engine.run(flow)
    source.remove("1002")
    assert engine.run(flow).counts.deleted == 0


def test_a_record_a_complete_read_lacked_that_its_source_still_has_goes_on_as_read() -> None:
    source, engine = ListsSome(_order(1001), _order(1002)), MemoryEngine(ControlledClock())
    flow = _flow(source, fc.Full(delete_cap=1))
    engine.run(flow)
    source.unlisted.add("1002")
    source.put({**_order(1002), "total": Decimal("13.00")})
    assert _sent(engine.run(flow)) == [("upsert", "1002")]


class AnswersTwice(ListsSome):
    """A memory source whose fetch answers each key twice, in two blocks: `deleted_last` says which answer comes last."""

    def __init__(self, *orders: dict[str, object]) -> None:
        super().__init__(*orders)
        self.deleted_last = True

    def fetch(self, ctx: fc.Context, keys: Sequence[str]) -> Iterator[fc.Block]:
        found = fc.Block([self.records[key] for key in keys])
        gone = fc.Block(deletes=[fc.Deleted(key) for key in keys])
        yield from (found, gone) if self.deleted_last else (gone, found)


@pytest.mark.parametrize(
    ("deleted_last", "sent"), [(True, [("delete", "1002")]), (False, [("upsert", "1002")])], ids=["gone", "found"]
)
def test_a_record_a_complete_read_lacked_takes_the_last_answer_its_fetch_gave(
    deleted_last: bool, sent: list[tuple[str, str]]
) -> None:
    """Review 4, level 1.3: a fetch's answers keep the source's order, as a worker's do."""
    source, engine = AnswersTwice(_order(1001), _order(1002)), MemoryEngine(ControlledClock())
    flow = _flow(source, fc.Full(delete_cap=1))
    engine.run(flow)
    source.unlisted.add("1002")
    source.put({**_order(1002), "total": Decimal("13.00")})
    source.deleted_last = deleted_last
    assert _sent(engine.run(flow)) == sent


class ListsADelete(ListsSome):
    """A memory source whose list also says the keys it names are deleted; it notes the keys it is asked for."""

    def __init__(self, *orders: dict[str, object]) -> None:
        super().__init__(*orders)
        self.says_deleted: set[str] = set()
        self.asked: list[str] = []

    def read(
        self, ctx: fc.Context, pos: fc.Position | None, partition: fc.Partition | None = None
    ) -> Iterator[fc.Block]:
        listed = [each for key, each in self.records.items() if key not in self.unlisted | self.says_deleted]
        yield fc.Block(listed, deletes=[fc.Deleted(key) for key in sorted(self.says_deleted)], last=True)

    def fetch(self, ctx: fc.Context, keys: Sequence[str]) -> Iterator[fc.Block]:
        self.asked += keys
        yield from super().fetch(ctx, keys)


def _says_one_deleted_lacks_another(delete_cap: float) -> tuple[ListsADelete, fc.Flow, MemoryEngine]:
    """Ten stored orders; then the list says 1001 is deleted, and lacks 1002, which the source no longer has."""
    source = ListsADelete(*(_order(each) for each in range(1001, 1011)))
    engine = MemoryEngine(ControlledClock())
    flow = _flow(source, fc.Full(delete_cap=delete_cap))
    engine.run(flow)
    source.says_deleted.add("1001")  # the list says it is deleted, and its record is still there to fetch
    source.unlisted.add("1002")
    source.remove("1002")
    return source, flow, engine


def test_a_delete_a_complete_read_reports_is_the_sources_own_word_and_never_asked_about() -> None:
    """Review 2, level 1.2: a key the list says is deleted is not missing from it."""
    source, flow, engine = _says_one_deleted_lacks_another(delete_cap=1)
    result = engine.run(flow)
    assert (_sent(result), source.asked) == ([("delete", "1001"), ("delete", "1002")], ["1002"])


def test_a_reported_and_a_checked_delete_are_held_together_by_the_cap() -> None:
    """Review 3, level 2.1: two of ten deleted is over a cap of 10%, whichever way each delete was found."""
    _, flow, engine = _says_one_deleted_lacks_another(delete_cap=0.1)
    result = engine.run(flow)
    assert (_sent(result), result.counts.held) == ([], 2)


def test_an_empty_list_is_refused_before_what_it_lacked_is_fetched() -> None:
    """Review 2, level 2.5: the empty-list safeguard counts the list alone, as a worker does (review 4, test weakness 3)."""
    source, engine = ListsADelete(_order(1001), _order(1002)), MemoryEngine(ControlledClock())
    flow = _flow(source, fc.Full(delete_cap=1))
    engine.run(flow)
    source.unlisted |= {"1001", "1002"}  # the list gives nothing; a fetch still finds both
    assert (engine.run(flow).read_failure is not None, source.asked) == (True, [])


def _skips_1002(flow: fc.Flow) -> fc.Flow:
    @flow.dataset.transform
    def skip(change: fc.SourceChange, ctx: fc.Context) -> object:
        return fc.Skip if change.key == "1002" else change

    return flow


def _shape_only(flow: fc.Flow) -> fc.Flow:
    return flow


@pytest.mark.parametrize(
    ("unusable", "dataset", "transformed"),
    [
        (_order(1002), {}, _skips_1002),
        ({"order_id": 1002, "updated_at": 1}, {"shape": {"order_id": int, "total": Decimal}}, _shape_only),
    ],
    ids=["skipped by a transform", "set aside by the shape check"],
)
def test_a_list_whose_every_record_is_left_out_is_refused_before_what_it_lacked_is_fetched(
    unusable: dict[str, object], dataset: dict[str, object], transformed: Callable[[fc.Flow], fc.Flow]
) -> None:
    """Review 5, level 2.1: a worker counts the records that pass, so a list of none that pass is empty.

    Only the first case has the transform, so the second's record reaches the shape check (check of round 5, level 2.3).
    """
    source, engine = ListsADelete(_order(1001), unusable), MemoryEngine(ControlledClock())
    flow = transformed(_flow(source, fc.Full(delete_cap=1), **dataset))
    source.unlisted.add("1002")
    engine.run(flow)
    held = dict(engine.store.snapshot["orders"])
    source.unlisted.clear()
    source.remove("1001")  # the list gives 1002 alone; a fetch would say 1001 is gone

    result = engine.run(flow)

    assert (result.read_failure is not None, source.asked, _sent(result), engine.store.snapshot["orders"]) == (
        True,
        [],
        [],
        held,
    )


class TwoBlocks(fc.Source):
    """A source whose full read gives each list in a block of its own, the last one saying it is the last."""

    def __init__(self, *blocks: list[dict[str, object]]) -> None:
        self.blocks = blocks

    def read(
        self, ctx: fc.Context, pos: fc.Position | None, partition: fc.Partition | None = None
    ) -> Iterator[fc.Block]:
        for number, orders in enumerate(self.blocks, start=1):
            yield fc.Block(orders, last=number == len(self.blocks))


def test_a_list_whose_passing_copy_a_later_blocks_skipped_copy_replaces_is_not_empty() -> None:
    """Check of round 5, level 2.1: a worker counts each block's passing records, the later copy still winning."""
    source = TwoBlocks([_order(1001)], [_order(1001, updated_at=2)])
    flow = _flow(source, fc.Full())

    @flow.dataset.transform
    def skip_the_second(change: fc.SourceChange, ctx: fc.Context) -> object:
        return fc.Skip if change.record["updated_at"] == 2 else change

    result = MemoryEngine(ControlledClock()).run(flow)

    assert (result.read_failure, _sent(result)) == (None, [])


def test_a_copy_a_later_block_replaces_still_fails_the_version_when_its_shape_fails() -> None:
    """Codex round 6, level 2: a worker checks each block's copy as it crosses, so the first copy's failure counts."""
    invalid: dict[str, object] = {"order_id": 1001, "updated_at": 1}  # no total, which the shape needs
    valid = _order(1001, updated_at=2)
    source = TwoBlocks([invalid], [valid], [_order(1001, updated_at=3)])
    flow = _flow(source, fc.Full(), shape={"order_id": int, "total": Decimal}, on_invalid="fail_version")

    @flow.dataset.transform
    def skip_the_third(change: fc.SourceChange, ctx: fc.Context) -> object:
        return fc.Skip if change.record["updated_at"] == 3 else change

    result = MemoryEngine(ControlledClock()).run(flow)

    assert (result.read_failure, _sent(result)) == (
        "the shape check failed the read: record 1001: total is missing",
        [],
    )


class FetchFails(ListsSome):
    """A memory source whose list leaves out the keys it names, and whose fetch raises."""

    def fetch(self, ctx: fc.Context, keys: Sequence[str]) -> Iterator[fc.Block]:
        raise ConnectionError("the shop's database went away")


def test_an_error_of_the_fetch_fails_the_read() -> None:
    source, engine = FetchFails(_order(1001), _order(1002)), MemoryEngine(ControlledClock())
    flow = _flow(source, fc.Full(delete_cap=1))
    engine.run(flow)
    source.unlisted.add("1002")

    result = engine.run(flow)

    assert result.read_failure is not None and "ConnectionError: the shop's database went away" in result.read_failure


def test_a_fetched_record_the_shape_check_fails_the_version_for_fails_the_read() -> None:
    """The records a fetch finds go through the checks after the list's, each once (review 5, level 2.1)."""
    source, engine = ListsSome(_order(1001), _order(1002)), MemoryEngine(ControlledClock())
    flow = _flow(source, fc.Full(delete_cap=1), shape={"order_id": int, "total": Decimal}, on_invalid="fail_version")
    engine.run(flow)
    source.unlisted.add("1002")
    source.records["1002"] = {"order_id": 1002, "updated_at": 2}

    result = engine.run(flow)

    assert result.read_failure == "the shape check failed the read: record 1002: total is missing"


def test_an_empty_list_of_a_slice_never_loaded_is_refused() -> None:
    """Review 4, level 2.2: as a worker, which refuses a complete version that read nothing, held or not."""
    source = ShopSlices()
    source.by_shop[2] = []
    result = MemoryEngine(ControlledClock()).run(_flow(source, fc.Full(delete_cap=1), partition=fc.ByValue("shop")))
    assert (result.read_failure is not None, _sent(result)) == (True, [])


def test_a_list_that_only_reports_a_delete_is_not_empty() -> None:
    """Review 4, level 2.2: a worker counts a reported delete of a held record as a record read."""
    source, engine = ListsADelete(_order(1001)), MemoryEngine(ControlledClock())
    flow = _flow(source, fc.Full(delete_cap=1))
    engine.run(flow)
    source.says_deleted.add("1001")
    assert _sent(engine.run(flow)) == [("delete", "1001")]


def test_an_empty_list_of_one_slice_is_refused_while_another_slice_lists_records() -> None:
    """Review 3, level 2.2: the empty-list safeguard is per slice, as a worker's."""
    source, engine = ShopSlices(), MemoryEngine(ControlledClock())
    flow = _flow(source, fc.Full(delete_cap=1), partition=fc.ByValue("shop"))
    engine.run(flow)
    source.by_shop[2] = []
    result = engine.run(flow)
    assert (result.read_failure is not None, _sent(result)) == (True, [])


class ReportsADeleteInShopTwo(ShopSlices):
    """A source split by shop whose shop 2 list says shop 1's order 1001 is deleted."""

    def read(
        self, ctx: fc.Context, pos: fc.Position | None, partition: fc.Partition | None = None
    ) -> Iterator[fc.Block]:
        assert partition is not None
        if partition.values["shop"] == 2:
            yield fc.Block(self.by_shop[2], deletes=[fc.Deleted("1001")], last=True)
        else:
            yield from super().read(ctx, pos, partition)


def test_a_delete_a_slice_reports_in_a_dataset_split_in_slices_fails_the_read() -> None:
    """Review 3, level 1.3: one slice's word could remove another's record; a worker refuses it too."""
    source, engine = ShopSlices(), MemoryEngine(ControlledClock())
    flow = _flow(source, fc.Full(delete_cap=1), partition=fc.ByValue("shop"))
    engine.run(flow)
    flow = _flow(ReportsADeleteInShopTwo(), fc.Full(delete_cap=1), partition=fc.ByValue("shop"))
    result = engine.run(flow)
    assert (result.read_failure is not None, _sent(result)) == (True, [])


def test_a_slice_a_split_read_no_longer_reads_is_not_checked() -> None:
    source, engine = ShopSlices(), MemoryEngine(ControlledClock())
    flow = _flow(source, fc.Full(delete_cap=1), partition=fc.ByValue("shop"))
    engine.run(flow)
    del source.by_shop[2]
    assert engine.run(flow).counts.deleted == 0


def test_a_split_read_that_crashed_resumes_with_the_slices_it_had_not_finished() -> None:
    source, engine = CrashesInShopTwo(), MemoryEngine(ControlledClock())
    flow = _flow(source, fc.Full(delete_cap=0.5), partition=fc.ByValue("shop"))
    assert engine.run(flow).read_failure is not None
    assert _sent(engine.run(flow)) == [("upsert", "1001"), ("upsert", "1002")]
    assert source.read_slices == [1, 2, 2]


def _ends_early_after_a_complete_read() -> tuple[NeverLast, fc.Flow, MemoryEngine]:
    """Two stored orders from a complete read; then the read ends without its last block, listing 1001 alone."""
    source, engine = NeverLast(_order(1001), _order(1002), last=True), MemoryEngine(ControlledClock())
    flow = _flow(source, fc.Full(delete_cap=1))
    engine.run(flow)
    source.orders, source.last = [_order(1001)], False
    return source, flow, engine


def test_a_full_read_that_ends_without_its_last_block_fails() -> None:
    """Review 4, level 2.1: as on a worker, which fails it saying the package said it was done too soon."""
    _, flow, engine = _ends_early_after_a_complete_read()
    result = engine.run(flow)
    assert (result.read_failure is not None, _sent(result)) == (True, [])


def test_a_full_read_that_ends_without_its_last_block_sends_no_delete_it_reported() -> None:
    """Review 4, test weakness 2: a delete the source reports is its own word, but an incomplete read seals nothing."""
    source, flow, engine = _ends_early_after_a_complete_read()
    source.deletes = [fc.Deleted("1002")]
    assert _sent(engine.run(flow)) == []


def test_a_record_without_its_key_is_set_aside() -> None:
    result = MemoryEngine(ControlledClock()).run(_flow(NeverLast({"total": 1}, _order(1001))))
    assert result.set_aside("dw") == [SetAside("(no key)", "the record has no order_id, the dataset's key")]
    assert _sent(result) == [("upsert", "1001")]


def test_dataset_transforms_change_skip_or_set_aside_a_record_with_the_reason() -> None:
    source = MemorySource([_order(each) for each in range(1001, 1007)], key="order_id")
    flow = _flow(source, fc.Full(delete_cap=1))

    @flow.dataset.transform
    def clean(change: fc.SourceChange, ctx: fc.Context) -> object:
        match change.key:
            case "1002":
                return fc.Skip
            case "1003":
                return [change, change]
            case "1004":
                return "not a change"
            case "1005":
                return fc.SourceChange("9999", change.record)
            case "1006":
                raise ValueError("the total cannot be read")
            case _:
                return fc.SourceChange(change.key, {**change.record, "total": Decimal("13.00")})

    engine = MemoryEngine(ControlledClock())
    result = engine.run(flow)
    assert [change.record for change in result.received("dw")] == [{**_order(1001), "total": Decimal("13.00")}]
    assert [aside.reason for aside in result.set_aside("dw")] == [
        "a dataset transform returned several records; only a route transform may split one",
        "a dataset transform returned 'not a change', not a change or Skip",
        "a dataset transform changed the key from 1005 to 9999",
        "a dataset transform failed: ValueError: the total cannot be read",
    ]
    assert engine.run(flow).counts.deleted == 0  # a key a transform skips or sets aside is still at the source


def test_a_record_without_the_field_its_slice_comes_from_is_set_aside() -> None:
    source = MemorySource([_order(1001), {"order_id": 1002, "updated_at": 1}], key="order_id", cursor="updated_at")
    result = MemoryEngine(ControlledClock()).run(_flow(source, partition=fc.ByValue("shop")))
    assert result.set_aside("dw") == [SetAside("1002", "the record has no shop, which the slice's shop comes from")]


def test_an_error_of_the_source_fails_the_read_and_the_next_run_resumes_it() -> None:
    source, engine = FailsOnce(), MemoryEngine(ControlledClock())
    flow = _flow(source)
    first = engine.run(flow)
    assert first.read_failure is not None
    assert "ConnectionError: the shop's database went away" in first.read_failure
    assert _sent(first) == []
    assert _sent(engine.run(flow)) == [("upsert", "1001"), ("upsert", "1002")]


def test_a_shape_check_that_fails_the_version_seals_nothing() -> None:
    source = MemorySource([_order(1001), {"order_id": 1002, "updated_at": 1}], key="order_id", cursor="updated_at")
    flow = _flow(source, shape={"order_id": int, "total": Decimal}, on_invalid="fail_version")
    result = MemoryEngine(ControlledClock()).run(flow)
    assert result.read_failure == "the shape check failed the read: record 1002: total is missing"
    assert _sent(result) == []


def test_an_empty_complete_read_fails_unless_the_dataset_allows_it() -> None:
    for allow_empty, failed in ((False, True), (True, False)):
        source, engine = FetchingMemorySource([_order(1001)], key="order_id"), MemoryEngine(ControlledClock())
        flow = _flow(source, fc.Full(delete_cap=1), allow_empty=allow_empty)
        engine.run(flow)
        source.remove("1001")
        result = engine.run(flow)
        assert (result.read_failure is not None, _sent(result)) == (failed, [] if failed else [("delete", "1001")])


def test_a_delete_of_a_key_never_stored_sends_nothing() -> None:
    source = MemorySource([_order(1001)], key="order_id", cursor="updated_at")
    source.put(_order(1002))
    source.delete("1002")
    result = MemoryEngine(ControlledClock()).run(_flow(source))
    assert (_sent(result), result.counts.deleted) == ([("upsert", "1001")], 0)


class LastBlockWithoutCursor(fc.Source):
    """A source whose last block carries no cursor; notes the positions it is given."""

    def __init__(self) -> None:
        self.asked: list[fc.Position | None] = []

    def read(
        self, ctx: fc.Context, pos: fc.Position | None, partition: fc.Partition | None = None
    ) -> Iterator[fc.Block]:
        self.asked.append(pos)
        yield fc.Block([_order(1001)], cursor=5)
        yield fc.Block(last=True)


def test_a_block_without_a_cursor_keeps_the_position_the_read_reached() -> None:
    source, engine = LastBlockWithoutCursor(), MemoryEngine(ControlledClock())
    flow = _flow(source)
    engine.run(flow)
    engine.run(flow)
    assert source.asked == [None, 5]


def test_a_dataset_transform_looks_up_a_dataset_given_to_the_run() -> None:
    flow = _flow(MemorySource([_order(1001)], key="order_id"), fc.Full(delete_cap=1))

    @flow.dataset.transform
    def with_customer_name(change: fc.SourceChange, ctx: RunContext) -> fc.SourceChange:
        customer = ctx.lookup("customers").get(str(change.record["shop"])) or {}
        return fc.SourceChange(change.key, {**change.record, "customer_name": customer.get("name")})

    customers: dict[str, dict[str, Mapping[str, object]]] = {"customers": {"1": {"name": "Ada"}}}
    result = MemoryEngine(ControlledClock()).run(flow, lookups=customers)
    assert [(each.record or {}).get("customer_name") for each in result.received("dw")] == ["Ada"]


def test_each_slice_of_a_table_is_read_through_its_rows_source() -> None:
    first = MemorySource([_order(1001)], key="order_id", cursor="updated_at")
    second = MemorySource([_order(1002), _order(1003)], key="order_id", cursor="updated_at")
    table = fc.Slices("shop", [fc.Slice("shop-a", source=first), fc.Slice("shop-b", source=second)])
    orders = fc.Dataset("orders", source=table, key="order_id", change=fc.Cursor("updated_at"))
    dw = MemoryDestination("dw")

    MemoryEngine(ControlledClock()).run(fc.Flow("orders-sync", orders, to=[dw]))

    assert sorted(str(record["shop"]) for record in dw.records.values()) == ["shop-a", "shop-b", "shop-b"]


def test_a_source_given_to_the_run_reads_every_row_of_a_table() -> None:
    table = fc.Slices("shop", [fc.Slice("shop-a", source=NeverLast()), fc.Slice("shop-b", source=NeverLast())])
    # shop-b's one record is shop-a's key: none of its own passes, an empty list a worker refuses unless allowed
    orders = fc.Dataset("orders", source=table, key="order_id", change=fc.Full(), allow_empty=True)
    flow = fc.Flow("orders-sync", orders, to=[MemoryDestination("dw")])

    result = MemoryEngine(ControlledClock()).run(flow, sources={"orders": NeverLast(_order(1001), last=True)})

    assert result.counts.read == 2


def _two_stores_with(first: list[dict[str, object]], second: list[dict[str, object]]) -> fc.Flow:
    a = MemorySource(first, key="order_id", cursor="updated_at")
    b = MemorySource(second, key="order_id", cursor="updated_at")
    table = fc.Slices("shop", [fc.Slice("shop-a", source=a), fc.Slice("shop-b", source=b)])
    orders = fc.Dataset("orders", source=table, key="order_id", change=fc.Cursor("updated_at"))
    return fc.Flow("orders-sync", orders, to=[MemoryDestination("dw")])


def test_a_key_two_rows_read_in_one_run_stays_the_first_rows() -> None:
    flow = _two_stores_with([_order(1001)], [_order(1001, updated_at=2)])

    result = MemoryEngine(ControlledClock()).run(flow)

    assert [(change.record or {}).get("shop") for change in result.received("dw")] == ["shop-a"]
    assert result.by_route_set_aside["dw"] == [
        SetAside(
            "1001", "key 1001 is already shop-a's; make keys unique per shop, e.g. a key field that includes the shop"
        )
    ]


def test_a_key_another_row_holds_from_an_earlier_run_is_set_aside() -> None:
    engine = MemoryEngine(ControlledClock())
    engine.run(_two_stores_with([_order(1001)], []))

    result = engine.run(_two_stores_with([], [_order(1001, updated_at=2)]))

    assert (_sent(result), [each.key for each in result.by_route_set_aside["dw"]]) == ([], ["1001"])


class StoreSales(fc.Source):
    """The `Slices` docstring's example: a store's sales, keyed by `sale_ref`, its store then its sale id."""

    def __init__(self, *sale_ids: int) -> None:
        self.sale_ids = sale_ids

    def read(
        self, ctx: fc.Context, pos: fc.Position | None, partition: fc.Partition | None = None
    ) -> Iterator[fc.Block]:
        assert partition is not None
        store = partition.values["store"]
        yield fc.Block([{"sale_ref": f"{store}-{each}", "sale_id": each} for each in self.sale_ids], last=True)


def test_a_key_that_includes_the_store_keeps_two_stores_sales_of_one_id_apart() -> None:
    table = fc.Slices(
        "store", [fc.Slice("store-01", source=StoreSales(1001)), fc.Slice("store-02", source=StoreSales(1001))]
    )
    sales = fc.Dataset("sales", source=table, key="sale_ref", change=fc.Full())
    dw = MemoryDestination("dw")

    MemoryEngine(ControlledClock()).run(fc.Flow("store-sales", sales, to=[dw]))

    assert sorted(dw.records) == ["store-01-1001#0", "store-02-1001#0"]


def test_a_key_held_by_a_row_no_longer_in_the_table_moves_to_the_row_that_reads_it() -> None:
    engine = MemoryEngine(ControlledClock())
    engine.run(_two_stores_with([_order(1001)], []))
    only_b = fc.Slices("shop", [fc.Slice("shop-b", source=MemorySource([_order(1001, updated_at=2)], key="order_id"))])
    orders = fc.Dataset("orders", source=only_b, key="order_id", change=fc.Full())

    result = engine.run(fc.Flow("orders-sync", orders, to=[MemoryDestination("dw")]))

    assert (_sent(result), result.by_route_set_aside["dw"]) == ([("upsert", "1001")], [])


def test_a_key_stored_before_the_dataset_was_read_from_a_table_moves_to_the_row_that_reads_it() -> None:
    engine = MemoryEngine(ControlledClock())
    whole = fc.Dataset("orders", source=MemorySource([_order(1001)], key="order_id"), key="order_id", change=fc.Full())
    engine.run(fc.Flow("orders-sync", whole, to=[MemoryDestination("dw")]))  # stored in the slice {}

    result = engine.run(_two_stores_with([_order(1001, updated_at=2)], []))

    assert (_sent(result), result.by_route_set_aside["dw"]) == ([("upsert", "1001")], [])


class GivesBlocks(fc.Source):
    """A source that gives the blocks a test sets, one after another."""

    def __init__(self) -> None:
        self.blocks: list[fc.Block] = []

    def read(
        self, ctx: fc.Context, pos: fc.Position | None, partition: fc.Partition | None = None
    ) -> Iterator[fc.Block]:
        yield from self.blocks


GONE = [fc.Deleted("1001")]


@pytest.mark.parametrize(
    ("held", "blocks", "sent"),
    [
        ([_order(1001)], [fc.Block(deletes=GONE), fc.Block([_order(1001)], last=True)], []),
        ([_order(1001)], [fc.Block([_order(1001)]), fc.Block(deletes=GONE, last=True)], [("delete", "1001")]),
        ([], [fc.Block([_order(1001)]), fc.Block(deletes=GONE, last=True)], []),
    ],
    ids=["back after its delete", "deleted after it was given", "new, then deleted"],
)
def test_the_last_a_read_says_of_a_record_counts(
    held: list[dict[str, object]], blocks: list[fc.Block], sent: list[tuple[str, str]]
) -> None:
    source, engine = GivesBlocks(), MemoryEngine(ControlledClock())
    flow = _flow(source)
    source.blocks = [fc.Block(held, last=True)]
    engine.run(flow)
    source.blocks = blocks
    assert _sent(engine.run(flow)) == sent
