"""The test kit (fcon_sdk.testing): memory connectors, the connector kit's checks, the pytest fixtures, and a broken engine failing the contract."""

from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import cast

import pytest

import fcon_sdk as fc
from fcon_sdk.changes import Record
from fcon_sdk.engine import ControlledClock, MemoryEngine, RunResult
from fcon_sdk.engine.context import context_for
from fcon_sdk.testing import (
    KitFailure,
    MemoryDestination,
    MemorySource,
    SearchFirstDestination,
    check_current,
    check_fetch,
    check_resend_after_crash,
    check_resend_after_retry,
    check_source_resumes,
)
from fcon_sdk.testing.contract import ContractBroken, new_records_are_sent

ORDERS = [{"order_id": 1001, "total": Decimal("12.00")}, {"order_id": 1002, "total": Decimal("13.00")}]


def _ctx() -> fc.Context:
    return context_for(MemoryDestination("kit"), "kit", ControlledClock(), {}, {})


class Appends(fc.Destination):
    """A destination that adds a new copy of a record each time it is sent one, though it says it updates by key."""

    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.rows: list[str] = []

    def write_each(self, ctx: fc.Context, change: fc.Change) -> fc.Outcome:
        self.rows.append(change.key)
        return fc.Outcome("applied")


class FindsByKey(fc.Destination):
    """A search-first destination whose `find()` looks a change up by its key, not its `change_id`."""

    write_mode = "upsert"
    repeat_safe = "search_first"

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.rows: list[str] = []

    def write_each(self, ctx: fc.Context, change: fc.Change) -> fc.Outcome:
        self.rows.append(change.key)
        return fc.Outcome("applied")

    def find(self, ctx: fc.Context, change: fc.Change) -> fc.Outcome | None:
        return fc.Outcome("applied") if change.key in self.rows else None


LINES = [{"order_id": 1001, "line": 1}, {"order_id": 1001, "line": 2}]


class SkipsOnResume(MemorySource):
    """A memory source that skips one record when it resumes."""

    def read(
        self, ctx: fc.Context, pos: fc.Position | None, partition: fc.Partition | None = None
    ) -> Iterator[fc.Block]:
        blocks = super().read(ctx, pos, partition)
        if pos is not None:
            next(blocks, None)
        yield from blocks


class NoLastBlock(fc.Source):
    """A source whose read never says it ended."""

    def read(
        self, ctx: fc.Context, pos: fc.Position | None, partition: fc.Partition | None = None
    ) -> Iterator[fc.Block]:
        yield fc.Block(ORDERS)


class EmptyFirst(fc.Source):
    """A source whose first block is empty and whose resume loses everything after it."""

    def read(
        self, ctx: fc.Context, pos: fc.Position | None, partition: fc.Partition | None = None
    ) -> Iterator[fc.Block]:
        if pos is None:
            yield fc.Block(cursor=0)
            yield fc.Block(ORDERS, cursor=1, last=True)
        else:
            yield fc.Block(last=True)


def test_a_memory_source_reads_from_its_position_by_a_time_or_a_date() -> None:
    for first, second in (
        (datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 11, 2, tzinfo=UTC)),
        (date(2026, 11, 1), date(2026, 11, 2)),
    ):
        source = MemorySource([{"id": 1, "at": second}, {"id": 2, "at": first}], key="id", cursor="at")
        blocks = list(source.read(_ctx(), first.isoformat()))
        assert ([[row["id"] for row in each.records] for each in blocks], blocks[-1].cursor) == (
            [[2, 1]],
            second.isoformat(),
        )


def test_a_memory_source_spells_another_cursor_value_as_text_and_refuses_a_position_of_another_kind() -> None:
    source = MemorySource([{"id": 1, "at": Decimal("1.5")}], key="id", cursor="at")
    assert [each.cursor for each in source.read(_ctx(), None)] == ["1.5"]
    with pytest.raises(TypeError, match="the position 2 cannot be compared with the cursor value '1.5'"):
        list(source.read(_ctx(), 2))


def test_a_memory_source_without_a_cursor_resumes_from_its_offset() -> None:
    source = MemorySource(ORDERS, key="order_id", block_size=1)
    assert [each.cursor for each in source.read(_ctx(), None)] == [{"offset": 1}, {"offset": 2}]
    assert [len(each.records) for each in source.read(_ctx(), {"offset": 1})] == [1]
    assert [len(each.records) for each in source.read(_ctx(), {"offset": "x"})] == [1, 1]


def test_a_memory_destination_keeps_each_piece_of_a_key_under_its_own_id() -> None:
    ledger = MemoryDestination("ledger")
    pieces = [fc.Change(f"1001#{n}", "upsert", "1001", {"item": item}, "k") for n, item in enumerate(["pen", "ink"])]
    outcomes = [ledger.apply(piece) for piece in pieces]
    assert [each.dest_id for each in outcomes] == ["1001#0", "1001#1"]
    assert ledger.records == {"1001#0": {"item": "pen"}, "1001#1": {"item": "ink"}}


def test_a_search_first_destination_finds_a_delete_already_done() -> None:
    dw = SearchFirstDestination("dw")
    gone = fc.Change("1001#0", "delete", "1001", None, "k", maybe_sent=True)
    assert dw.find(_ctx(), gone) == fc.Outcome("already_current")
    dw.records["1001#0"] = ORDERS[0]
    assert dw.find(_ctx(), gone) is None


def test_the_crash_check_passes_a_destination_that_updates_by_key() -> None:
    dw = MemoryDestination("crm")
    check_resend_after_crash(dw, ORDERS, lambda: [each["order_id"] for each in dw.records.values()], key="order_id")


def test_the_checks_count_keys_read_back_as_their_values() -> None:
    dw = MemoryDestination("crm")
    check_resend_after_crash(dw, ORDERS, lambda: [each["order_id"] for each in dw.records.values()], key="order_id")


def test_the_crash_check_catches_a_second_copy() -> None:
    crm = Appends("crm")
    with pytest.raises(KitFailure, match="1001 is at crm 2 times after a crash halfway through a write, sent again"):
        check_resend_after_crash(crm, ORDERS, lambda: crm.rows, key="order_id", ctx=_ctx())


def test_the_retry_check_catches_a_second_copy() -> None:
    crm = Appends("crm")
    with pytest.raises(KitFailure, match="1001 is at crm 2 times after asking to try again halfway through a write"):
        check_resend_after_retry(crm, ORDERS, lambda: crm.rows, key="order_id")


def test_the_checks_ask_find_first_for_a_search_first_destination() -> None:
    dw = SearchFirstDestination("crm")
    check_resend_after_retry(dw, ORDERS[:1], lambda: [each["order_id"] for each in dw.records.values()], key="order_id")
    assert dw.found == ["1001#0"]


def test_the_checks_send_records_of_one_key_as_its_pieces() -> None:
    dw = SearchFirstDestination("crm")
    check_resend_after_crash(dw, LINES, lambda: [each["order_id"] for each in dw.records.values()], key="order_id")
    assert dw.found == ["1001#0", "1001#1"]


def test_the_crash_check_catches_find_searching_a_split_piece_by_its_key() -> None:
    crm = FindsByKey("crm")
    with pytest.raises(KitFailure, match="1001 is at crm 1 times after a crash halfway through a write, sent again"):
        check_resend_after_crash(crm, LINES, lambda: crm.rows, key="order_id")


def test_the_resume_check_passes_a_source_that_resumes_where_it_stopped() -> None:
    check_source_resumes(MemorySource(ORDERS, key="order_id", block_size=1), key="order_id", ctx=_ctx())


def test_the_resume_check_names_the_record_lost_and_where_the_read_resumed() -> None:
    orders = [*ORDERS, {"order_id": 1003}]
    with pytest.raises(KitFailure, match="1002 is lost when the read resumes after 1001"):
        check_source_resumes(SkipsOnResume(orders, key="order_id", block_size=1), key="order_id")
    with pytest.raises(KitFailure, match="1001 is lost when the read resumes after block 1"):
        check_source_resumes(EmptyFirst(), key="order_id")


def test_the_resume_check_needs_a_last_block() -> None:
    with pytest.raises(KitFailure, match="the read did not end with a last block"):
        check_source_resumes(NoLastBlock(), key="order_id")


class Fetches(MemorySource):
    """A memory source that fetches by key; its subclasses each get it wrong in one way."""

    def fetch(self, ctx: fc.Context, keys: Sequence[str]) -> Iterator[fc.Block]:
        held = {str(record["order_id"]): record for record in ORDERS}
        gone = [fc.Deleted(key) for key in keys if key not in held]
        yield fc.Block([held[key] for key in keys if key in held], deletes=gone, last=True)


def _check_fetch(source: MemorySource) -> None:
    check_fetch(source, key="order_id", missing="9999", ctx=_ctx())


def test_the_fetch_check_passes_a_source_that_gives_each_record_as_it_is_read() -> None:
    _check_fetch(Fetches(ORDERS, key="order_id"))


class DeletesAll(Fetches):
    """Says every key asked for is gone."""

    def fetch(self, ctx: fc.Context, keys: Sequence[str]) -> Iterator[fc.Block]:
        yield fc.Block(deletes=[fc.Deleted(key) for key in keys], last=True)


class SaysNothingOfAny(Fetches):
    """Answers nothing about any key."""

    def fetch(self, ctx: fc.Context, keys: Sequence[str]) -> Iterator[fc.Block]:
        yield fc.Block(last=True)


class SpellsTotalsOtherwise(Fetches):
    """Gives each record's total as text, where its read gives a number."""

    def fetch(self, ctx: fc.Context, keys: Sequence[str]) -> Iterator[fc.Block]:
        for block in super().fetch(ctx, keys):
            yield fc.Block(
                [{**each, "total": str(each["total"])} for each in block.records], deletes=block.deletes, last=True
            )


class ScalesTotalsOtherwise(Fetches):
    """Gives each record's total to one place, 12.0 where its read gives 12.00: equal numbers, another fingerprint."""

    def fetch(self, ctx: fc.Context, keys: Sequence[str]) -> Iterator[fc.Block]:
        for block in super().fetch(ctx, keys):
            records = [
                {**each, "total": cast(Decimal, each["total"]).quantize(Decimal("0.1"))} for each in block.records
            ]
            yield fc.Block(records, deletes=block.deletes, last=True)


class DeletesOneNotAsked(Fetches):
    """Answers every key well, and also says a key no one asked for is gone."""

    def fetch(self, ctx: fc.Context, keys: Sequence[str]) -> Iterator[fc.Block]:
        for block in super().fetch(ctx, keys):
            yield fc.Block(block.records, deletes=[*block.deletes, fc.Deleted("5555")], last=True)


class LeavesOutTheMissing(Fetches):
    """Never says a key is not there."""

    def fetch(self, ctx: fc.Context, keys: Sequence[str]) -> Iterator[fc.Block]:
        yield from (fc.Block(block.records, last=True) for block in super().fetch(ctx, keys))


class NeverEnds(Fetches):
    """Fetches with no last block."""

    def fetch(self, ctx: fc.Context, keys: Sequence[str]) -> Iterator[fc.Block]:
        yield from (fc.Block(block.records, deletes=block.deletes) for block in super().fetch(ctx, keys))


@pytest.mark.parametrize(
    ("source", "why"),
    [
        (DeletesAll, r"1001 is at the source, and fetch\(\) said Deleted"),
        (SaysNothingOfAny, r"1001 is at the source, and fetch\(\) gave no record"),
        (SpellsTotalsOtherwise, "1001 is not fetched as it is read"),
        (ScalesTotalsOtherwise, "1001 is not fetched as it is read"),
        (DeletesOneNotAsked, r"5555 was not asked for, and fetch\(\) said Deleted for it"),
        (LeavesOutTheMissing, r"9999 is not at the source, and fetch\(\) did not say Deleted"),
        (NeverEnds, "the fetch did not end with a last block"),
    ],
)
def test_the_fetch_check_names_what_a_source_gets_wrong(source: type[Fetches], why: str) -> None:
    with pytest.raises(KitFailure, match=why):
        _check_fetch(source(ORDERS, key="order_id"))


class Readable(MemoryDestination):
    """A memory destination that says what it has now; its subclasses each get it wrong in one way."""

    def current(self, ctx: fc.Context, changes: Sequence[fc.Change]) -> Mapping[str, Record | None]:
        return {change.change_id: self.records.get(change.change_id) for change in changes}


def _check_current(destination: MemoryDestination) -> None:
    check_current(destination, ORDERS, lambda: destination.records.values(), key="order_id")


def test_the_current_check_passes_a_destination_that_says_what_it_has() -> None:
    _check_current(Readable("tills"))


def test_the_current_check_asks_nothing_of_a_destination_that_cannot_be_read() -> None:
    crm = MemoryDestination("crm")
    _check_current(crm)
    assert crm.records == {}


def test_the_current_check_catches_a_read_that_changes_the_destination() -> None:
    class Touches(Readable):
        def current(self, ctx: fc.Context, changes: Sequence[fc.Change]) -> Mapping[str, Record | None]:
            self.records["seen"] = {"order_id": len(self.records)}
            return super().current(ctx, changes)

    with pytest.raises(KitFailure, match=r"current\(\) changed what tills has"):
        _check_current(Touches("tills"))


def test_the_current_check_catches_a_record_given_for_one_not_there() -> None:
    class Invents(Readable):
        def current(self, ctx: fc.Context, changes: Sequence[fc.Change]) -> Mapping[str, Record | None]:
            return {change.change_id: change.record for change in changes}

    with pytest.raises(KitFailure, match=r"1001#0 is not at tills, and current\(\) did not say None for it"):
        _check_current(Invents("tills"))


def test_the_current_check_catches_a_record_not_there_left_unanswered() -> None:
    class SaysNothing(Readable):
        def current(self, ctx: fc.Context, changes: Sequence[fc.Change]) -> Mapping[str, Record | None]:
            return {}

    with pytest.raises(KitFailure, match=r"1001#0 is not at tills, and current\(\) did not say None for it"):
        _check_current(SaysNothing("tills"))


def test_the_current_check_catches_a_record_written_that_is_not_given_back() -> None:
    class Forgets(Readable):
        def current(self, ctx: fc.Context, changes: Sequence[fc.Change]) -> Mapping[str, Record | None]:
            return dict.fromkeys((change.change_id for change in changes), None)

    with pytest.raises(KitFailure, match=r"1001#0 was written to tills, and current\(\) gave no record for it"):
        _check_current(Forgets("tills"))


@pytest.mark.parametrize("given", [{"total": 12.5}, {"amount": Decimal(12)}], ids=["another-value", "another-name"])
def test_the_current_check_names_a_field_not_given_back_as_it_was_written(given: Record) -> None:
    class Garbles(Readable):
        def current(self, ctx: fc.Context, changes: Sequence[fc.Change]) -> Mapping[str, Record | None]:
            found = super().current(ctx, changes)
            return {each: record and {"order_id": record["order_id"], **given} for each, record in found.items()}

    with pytest.raises(KitFailure, match=r"the total of 1001#0 is not what was written to tills"):
        _check_current(Garbles("tills"))


def test_the_current_check_takes_a_value_kept_in_another_type() -> None:
    class SpellsOut(Readable):
        def current(self, ctx: fc.Context, changes: Sequence[fc.Change]) -> Mapping[str, Record | None]:
            found = super().current(ctx, changes)
            return {each: record and {name: str(record[name]) for name in record} for each, record in found.items()}

    _check_current(SpellsOut("tills"))


class MarksDeleted(Readable):
    """A destination that keeps a deleted record, marked, and gives it as one still there."""

    def apply(self, change: fc.Change) -> fc.Outcome:
        if change.op == "delete":
            self.records[change.change_id] = {**self.records[change.change_id], "deleted": True}
            return fc.Outcome("applied")
        return super().apply(change)


def test_the_current_check_catches_a_deleted_record_still_given() -> None:
    with pytest.raises(KitFailure, match=r"1001#0 is not at tills, and current\(\) did not say None for it"):
        _check_current(MarksDeleted("tills"))


def test_the_current_check_deletes_nothing_at_a_destination_that_skips_deletes() -> None:
    tills = MarksDeleted("tills")
    tills.deletes = "skip"
    _check_current(tills)
    assert list(tills.records.values()) == ORDERS


def test_the_current_check_hands_over_the_ids_the_destination_gave() -> None:
    class ReadsById(Readable):
        def current(self, ctx: fc.Context, changes: Sequence[fc.Change]) -> Mapping[str, Record | None]:
            by_id = {change.change_id: change.dest_ids.get(change.change_id) for change in changes}
            return {each: None if dest_id is None else self.records.get(dest_id) for each, dest_id in by_id.items()}

    _check_current(ReadsById("tills"))


def test_the_fixtures_give_an_empty_engine_on_the_tests_clock(
    fcon_engine: MemoryEngine, fcon_clock: ControlledClock
) -> None:
    assert fcon_engine.clock is fcon_clock
    assert fcon_engine.store.states == {}


class _Forgetful:
    """An engine that runs nothing: every contract scenario must catch it."""

    def run(self, flow: fc.Flow, **_: object) -> RunResult:
        return RunResult()


def test_a_contract_scenario_catches_an_engine_that_breaks_it() -> None:
    with pytest.raises(
        ContractBroken, match=r"what dw took: expected \[\('upsert', '1001'\), \('upsert', '1002'\)\], got \[\]"
    ):
        new_records_are_sent(lambda clock: _Forgetful())  # pyright: ignore[reportArgumentType]
