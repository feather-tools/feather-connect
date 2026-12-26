"""Whether a complete read's source fetches a record by its key (newest-version-wins, design decision 7; task 3.12).

The worker reads it from the catalog's definition at the task's version: the source's own, or, for
a slice of a dataset read from a table, its row's, when the package's library says its host
fetches through a row's source; a package built with an earlier library says nothing, and fetches none.
"""

from uuid import UUID

import pytest

from fcon_sdk.values import JsonValue
from fcon_server.worker.checks import can_fetch
from fcon_server.worker.definitions import PartitionDefinition

FETCHES: dict[str, object] = {"implements": ["fetch"]}
LISTS: dict[str, object] = {"implements": []}


def a_slice(definition: dict[str, object], values: dict[str, JsonValue] | None = None) -> PartitionDefinition:
    """A slice of `values` of a dataset of this definition."""
    return PartitionDefinition(
        UUID(int=1), "shop-flows.sales", "shop-flows", values or {}, None, definition, UUID(int=2)
    )


def a_table(*, fetches_by_row: bool | None) -> dict[str, object]:
    """A dataset read from a table of two stores, the second's source fetching, written by a library that says so or not."""
    rows: list[dict[str, object]] = [{"name": "store-01", "source": LISTS}, {"name": "store-02", "source": FETCHES}]
    table: dict[str, object] = {"field": "store", "rows": rows}
    if fetches_by_row is not None:
        table["fetches_by_row"] = fetches_by_row
    return {"source": None, "slices": table}


SOURCES: list[tuple[object, bool]] = [(FETCHES, True), (LISTS, False), (None, False)]


@pytest.mark.parametrize(("source", "fetches"), SOURCES)
def test_a_dataset_fetches_when_its_source_does(source: object, fetches: bool):
    assert can_fetch(a_slice({"source": source})) is fetches


@pytest.mark.parametrize(("store", "fetches"), [("store-01", False), ("store-02", True)])
def test_a_slice_of_a_table_fetches_when_its_rows_source_does(store: str, fetches: bool):
    assert can_fetch(a_slice(a_table(fetches_by_row=True), {"store": store})) is fetches


def test_a_slice_of_a_table_of_a_package_built_earlier_fetches_none():
    assert can_fetch(a_slice(a_table(fetches_by_row=None), {"store": "store-02"})) is False
