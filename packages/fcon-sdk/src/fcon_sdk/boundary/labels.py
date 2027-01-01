"""The labels of the slices a block's records fall in, as a flow's `partition_labels` gives them (#209 candidate 4).

Only the package's process runs its code (R2.17), so the package host runs the function for each
slice the block's records name, from the records as they cross, masked, so the slice is the one the
supervisor sorts them into. A record that names no slice is set aside on the hub and labels nothing.
The labels ride in the block's header; the supervisor checks them again and keeps them on the slice.
A read labels each slice once, with the first block that names it: the header also carries the
deleted and skipped keys, so a header's labels take at most `LABELS_CAP`, and a block with more goes
after empty blocks that carry the rest.
A slice the function gives no label is sent `{}`, so the slice drops a label it had; so is every slice of
a dataset without the function, so labels an earlier version gave go once it is removed. Never imports
the server or the command line.
"""

import json
from collections.abc import Sequence

from fcon_sdk.boundary.blocks import CrossingRecord
from fcon_sdk.boundary.frames import HEADER_CAP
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


LABELS_CAP = HEADER_CAP // 8  # bytes of a block's header its labels take: deleted keys take half, skipped a quarter


class SliceLabeller:
    """The labels one read's blocks give the slices they name: each slice once a read, in a header with room for it."""

    def __init__(self, dataset: Dataset) -> None:
        """A labeller for one read of `dataset`, which has labelled no slice yet."""
        self._dataset = dataset
        self._labelled: set[str] = set()

    def of(self, records: Sequence[CrossingRecord]) -> list[dict[str, object]]:
        """The labels of the slices the records name that this read has not labelled, as `{"values", "labels"}`.

        What fits one block's share of its header: the rest wait for a later block that names them,
        as an event read's blocks keep coming.
        """
        return self._runs(records, whole=False)[0]

    def runs(self, records: Sequence[CrossingRecord]) -> list[list[dict[str, object]]]:
        """All the labels `of` would give, in runs that each fit a header's share; one run at least.

        The last rides with the block; the others go in empty blocks ahead of it, whose labels the
        hub keeps until the block's records meet their slices.
        """
        return self._runs(records, whole=True)

    def _runs(self, records: Sequence[CrossingRecord], *, whole: bool) -> list[list[dict[str, object]]]:
        """The labels in runs within `LABELS_CAP`, only the first unless `whole`.

        None for a dataset not split in slices; `{}` for each slice of one without
        `partition_labels`. Raises `Fail`, saying what to change, for labels `checked_labels`
        refuses; what the function itself raises goes on, as a transform's does.
        """
        if not self._dataset.scheme.fields:
            return [[]]
        labelled = self._dataset.partition_labels
        runs: list[list[dict[str, object]]] = [[]]
        size = 2  # the list's brackets
        for values in _slices_named(self._dataset, records):
            key = values_key(values)
            if key in self._labelled:
                continue
            try:
                labels = {} if labelled is None else checked_labels(self._dataset.scheme, labelled(values))
            except ValueError as err:
                raise Fail(f"partition_labels of the dataset {self._dataset.name}: {err}") from None
            entry: dict[str, object] = {"values": values, "labels": labels}
            more = len(json.dumps(entry, separators=(",", ":"))) + 1
            if size + more > LABELS_CAP and runs[-1]:
                if not whole:
                    break
                runs.append([])
                size = 2
            size += more
            self._labelled.add(key)
            runs[-1].append(entry)
        return runs
