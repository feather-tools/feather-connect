"""Order: which copy of a record counts, and when a version may go to a route (#31 point 7, R3.7, R3.22; `fcon_core`).

Within one read the last copy of a key counts. On a route, a partition's versions go strictly in
order: one waits until every earlier one is done for ordering (applied, skipped, superseded,
reversed or lost, #31 round 3's state machine); other partitions and routes go on.
"""

from collections.abc import Iterable, Mapping, Sequence

from fcon_sdk.changes import Block, Record
from fcon_sdk.core.keys import record_key

DONE_FOR_ORDERING = frozenset({"applied", "skipped", "superseded", "reversed", "lost"})


def last_copies(records: Sequence[Mapping[str, object]], key_field: str) -> list[Mapping[str, object]]:
    """Each key's last copy, in the order the last copies were read.

    Raises `ValueError` for a record without its key.
    """
    last = {record_key(record, key_field): index for index, record in enumerate(records)}
    return [records[index] for index in sorted(last.values())]


def last_answers(blocks: Iterable[Block], key_field: str) -> dict[str, Record | None]:
    """Each key's last answer in a fetch's blocks, in the source's order: its record, or None when it said the key is gone.

    A record without its key is no key's answer, and is left out. Raises `ValueError` for a block
    that both gives and deletes one key, since nothing says which came last.
    """
    answers: dict[str, Record | None] = {}
    for block in blocks:
        given = {str(record[key_field]): record for record in block.records if record.get(key_field) is not None}
        gone = dict.fromkeys(each.key for each in block.deletes)
        if both := given.keys() & gone:
            raise ValueError(
                f"a block both gives and deletes {len(both)} of its records: give each record's last state only"
            )
        answers |= given | gone
    return answers


def may_start(earlier: Iterable[str]) -> bool:
    """Whether a version's delivery may start, given the states of the partition's earlier deliveries on that route."""
    return all(state in DONE_FOR_ORDERING for state in earlier)
