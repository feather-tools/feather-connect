"""What a source that can't fetch one record by its key may not do (newest-version-wins, design decision 6)."""

from collections.abc import Iterator, Sequence

import fcon_sdk as fc
from fcon_sdk.core.fetch_rules import comparisons_without_fetch, full_reads_without_fetch
from fcon_sdk.testing import MemoryDestination


class Listing(fc.Source):
    """A shop that lists its orders whole, and can't fetch one."""

    def read(self, ctx: fc.Context, pos: object, partition: object = None) -> Iterator[fc.Block]:
        yield fc.Block([], last=True)

    def list_all(self, ctx: fc.Context) -> Iterator[fc.Block]:
        yield fc.Block([], last=True)


class Fetching(Listing):
    """The same shop, which also fetches an order by its key."""

    def fetch(self, ctx: fc.Context, keys: Sequence[str]) -> Iterator[fc.Block]:
        yield fc.Block([], last=True)


def flow(source: fc.Source, schedule: str | None = "0 3 * * *") -> fc.Flow:
    orders = fc.Dataset("orders", source=source, key="id", change=fc.Events())
    return fc.Flow("orders-sync", orders, to=[MemoryDestination("warehouse")], schedule=schedule)


def test_a_scheduled_flow_over_pushed_data_its_source_can_only_list_is_refused():
    [refused] = comparisons_without_fetch([flow(Listing())])

    assert (refused.code, refused.where, refused.message, refused.fix) == (
        "comparison-without-fetch",
        "flow orders-sync",
        (
            "the flow orders-sync compares the pushed dataset orders on a schedule,"
            " and its source can't fetch a record by its key"
        ),
        "Add fetch(ctx, keys) to the source, or take the flow's schedule away.",
    )


def test_a_source_that_also_fetches_may_be_compared():
    assert comparisons_without_fetch([flow(Fetching())]) == []


def test_pushed_data_with_no_schedule_is_never_compared():
    assert comparisons_without_fetch([flow(Listing(), schedule=None)]) == []


def polled(source: fc.Source) -> fc.Dataset:
    return fc.Dataset("orders", source=source, key="id", change=fc.Full())


def test_a_full_read_whose_source_cannot_fetch_is_warned_of():
    [warned] = full_reads_without_fetch([polled(Listing())])

    assert (warned.code, warned.where, warned.message, warned.fix) == (
        "full-read-without-fetch",
        "dataset orders",
        "a record a full read of orders no longer finds is kept, as its source can't fetch a record by its key",
        "Add fetch(ctx, keys) to the source, so the hub can ask for a record the list left out and delete it.",
    )


def test_a_full_read_whose_source_fetches_is_not_warned_of():
    assert full_reads_without_fetch([polled(Fetching())]) == []


def test_pushed_data_is_not_a_full_read():
    assert full_reads_without_fetch([flow(Listing()).dataset]) == []
