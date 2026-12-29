"""What a source that can't fetch one record by its key may not do (newest-version-wins, design decision 6)."""

from collections.abc import Iterator, Sequence

import pytest

import fcon_sdk as fc
from fcon_sdk.core.fetch_rules import comparisons_without_fetch, full_reads_without_fetch, triggers_without_their_calls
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


# -- several triggers on one polled dataset (issue 207, design decision 1) ---------------------------


class Reading(fc.Source):
    """A shop that only reads its changed orders by a cursor."""

    def read(self, ctx: fc.Context, pos: object, partition: object = None) -> Iterator[fc.Block]:
        yield fc.Block([], last=True)


class FetchingOnly(Reading):
    """A shop that reads its changed orders and fetches one, but can't list them all."""

    def fetch(self, ctx: fc.Context, keys: Sequence[str]) -> Iterator[fc.Block]:
        yield fc.Block([], last=True)


def triggered(source: fc.Source, **triggers: object) -> fc.Dataset:
    return fc.Dataset("orders", source=source, key="id", change=fc.Cursor("updated_at"), **triggers)  # pyright: ignore[reportArgumentType] - what the test gives


NIGHTLY = fc.Compare("0 2 * * *")


def test_webhooks_on_a_source_that_cannot_fetch_are_refused():
    [refused] = triggers_without_their_calls([triggered(Listing(), pushes=fc.Events())])

    assert (refused.code, refused.where, refused.message, refused.fix) == (
        "webhooks-without-fetch",
        "dataset orders",
        "webhooks on orders need a source that fetches a record by its id",
        "Add fetch(ctx, keys) to the source, or take pushes= away.",
    )


def test_webhooks_on_a_source_that_fetches_are_taken():
    assert triggers_without_their_calls([triggered(Fetching(), pushes=fc.Events())]) == []


@pytest.mark.parametrize(
    ("source", "missing"),
    [
        (Listing(), "fetch(ctx, keys)"),
        (FetchingOnly(), "list_all(ctx)"),
        (Reading(), "list_all(ctx) and fetch(ctx, keys)"),
    ],
)
def test_a_comparison_on_a_source_that_cannot_list_or_fetch_is_refused_naming_what_is_missing(
    source: fc.Source, missing: str
):
    [refused] = triggers_without_their_calls([triggered(source, compare=NIGHTLY)])

    assert (refused.code, refused.message, refused.fix) == (
        "comparison-without-list-or-fetch",
        "a comparison of orders needs a source that lists every record and fetches a record by its id",
        f"Add {missing} to the source, or take compare= away.",
    )


def test_a_comparison_on_a_source_that_lists_and_fetches_is_taken():
    assert triggers_without_their_calls([triggered(Fetching(), compare=NIGHTLY)]) == []


def test_a_polled_dataset_without_other_triggers_needs_no_calls():
    assert triggers_without_their_calls([triggered(Reading())]) == []
