"""A record read, made ready to cross to the supervisor: the dataset's transforms and shape check (#49 rounds 5 and 6).

Shared by every read the package host runs: a read from a position (`host.py`) and an event
seal's read of events or fetched keys (`event_reads.py`). An invalid record crosses with its
reason, never dropped, so the supervisor sets it aside.
"""

from fcon_sdk.boundary.blocks import CrossingRecord
from fcon_sdk.boundary.context import HostContext
from fcon_sdk.changes import Fail, Record, SourceChange
from fcon_sdk.core.shape import invalid_reasons
from fcon_sdk.declarations import Dataset
from fcon_sdk.engine.reading import transformed


class RecordFailed(Fail):
    """A lasting error of one record, `key`: the `end` frame names it, so an event seal sets aside only its events."""

    def __init__(self, reason: str, key: str) -> None:
        super().__init__(reason)
        self.key = key


def crossing(dataset: Dataset, record: Record, ctx: HostContext) -> CrossingRecord | None:
    """A record read, after the dataset transforms and the shape check: None when a transform skips it.

    A record without its key, one a transform could not take, and one that fails the shape cross
    with the reason, for the supervisor to set aside. Raises `Fail` for a misfit when the dataset
    asks a misfit to fail the read: a `RecordFailed`, naming its key.
    """
    if record.get(dataset.key_field) is None:
        return CrossingRecord("", record, f"the record has no {dataset.key_field}, the dataset's key")
    change = SourceChange(str(record[dataset.key_field]), record)
    for transform in dataset.transforms:
        outcome = transformed(change, transform, ctx)
        if outcome is None:
            return None
        if isinstance(outcome, str):
            return CrossingRecord(change.key, record, outcome)
        change = outcome
    shape = dataset.declared_shape
    reasons = [] if shape is None else invalid_reasons(shape, change.record)
    if reasons and dataset.on_invalid == "fail_version":
        raise RecordFailed(f"the shape check failed the read: record {change.key}: {'; '.join(reasons)}", change.key)
    return CrossingRecord(change.key, change.record, "; ".join(reasons) or None)
