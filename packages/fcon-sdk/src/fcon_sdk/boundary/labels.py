"""The labels of the slices a block's records fall in, as a flow's `partition_labels` gives them (#209 candidate 4).

Only the package's process runs its code (R2.17), so the package host runs the function for each
slice the block's records name, from the records as they cross, masked, so the slice is the one the
supervisor sorts them into. A record that names no slice is set aside on the hub and labels nothing.
The labels ride in the block's header; the supervisor checks them again and keeps them on the slice.
Never imports the server or the command line.
"""

from collections.abc import Sequence

from fcon_sdk.boundary.blocks import CrossingRecord
from fcon_sdk.changes import Fail
from fcon_sdk.core.keys import record_key
from fcon_sdk.core.partitions import Values, checked_labels, slice_of, values_key
from fcon_sdk.declarations import Dataset


def _slices_named(dataset: Dataset, records: Sequence[CrossingRecord]) -> list[Values]:
    """Each slice the records name, once, in the order first named; records that name none left out."""
    found: dict[str, Values] = {}
    for each in records:
        if each.invalid is not None or each.record.get(dataset.key_field) is None:
            continue
        try:
            values = slice_of(dataset.scheme, record_key(each.record, dataset.key_field), each.record)
        except ValueError:  # it lacks a field its slice comes from: set aside on the hub
            continue
        found.setdefault(values_key(values), values)
    return list(found.values())


def slice_labels(dataset: Dataset, records: Sequence[CrossingRecord]) -> list[dict[str, object]]:
    """The labels of each slice the records name, as `{"values": ..., "labels": ...}`; none without `partition_labels`.

    A slice the function gives no label is left out. Raises `Fail`, saying what to change, for
    labels `checked_labels` refuses; what the function itself raises goes on, as a transform's does.
    """
    labelled = dataset.partition_labels
    if labelled is None:
        return []
    given: list[dict[str, object]] = []
    for values in _slices_named(dataset, records):
        try:
            labels = checked_labels(dataset.scheme, labelled(values))
        except ValueError as err:
            raise Fail(f"partition_labels of the dataset {dataset.name}: {err}") from None
        if labels:
            given.append({"values": values, "labels": labels})
    return given
