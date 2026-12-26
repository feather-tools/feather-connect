"""What a destination has now for a block's changes, asked of its connector (approval-gate, decision 6; `fcon_core`).

The approval gate compares a change with it, and an approver sees it. The package host asks for the
worker, and anything that judges in one process asks here too. A connector without `current` is the
caller's to see first (`implements`). Reads only, by the connector's promise.
"""

from collections.abc import Mapping, Sequence
from typing import cast

from fcon_sdk.changes import Change, Record
from fcon_sdk.connectors import Context, Destination


def current_values(destination: Destination, ctx: Context, changes: Sequence[Change]) -> dict[str, Record | None]:
    """The destination's record of each change, by change id: None for one it lacks, left out for one it can't say.

    Raises `TypeError`, a programming error of the connector's, for an answer that is not that, and
    what `current` raises.
    """
    answer = cast(object, destination.current(ctx, changes))
    if not isinstance(answer, Mapping):
        raise TypeError(f"current() returned a {type(answer).__name__}, not the destination's records by change id")
    records = cast(Mapping[str, object], answer)
    if unasked := records.keys() - {change.change_id for change in changes}:
        raise TypeError(f"current() answered for {len(unasked)} change(s) it was not asked about")
    for record in records.values():
        if record is not None and not isinstance(record, Mapping):
            raise TypeError(f"current() gave a {type(record).__name__} for a change, not its record or None")
    return dict(cast(Mapping[str, Record | None], records))
