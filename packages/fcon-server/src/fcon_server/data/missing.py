"""What a complete read's list lacked, and what its source answered when asked for it (newest-version-wins, design decision 7).

A record is **missing** from a complete read when it is present in one of the read's slices, last
settled before the list was asked for (its kept answer older than `list_asked`, or none, as a
record kept before tickets), and none of the read's blocks names it. One settled since was read by
someone later, so its absence says nothing. The checks' answers are the read's blocks asked after
the list: a key listed with a record found, a delete for one found gone, and a key noted with no
ticket at all for one the source gave no answer for, for good (`Read.note_unanswered`). So what
is left to check is worked out again from what is stored, by any attempt.

Keys are checked in the order of their hash (`hash_order`), so the first answers are a fair sample
of all (ADR 0055).
"""

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass, field
from uuid import UUID

from fcon_server.data.blocks import decode_fingerprints, decode_keys
from fcon_server.data.versions import Dataset, StoredBlock, open_versions, stored_blocks
from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class _Key:
    """A record's key."""

    key: str


# The blocks of the read's open versions asked at a ticket or later, or with none.
_BLOCKS_SINCE = """
    SELECT block.id, block.created_at, block.version_id, block.number, block.kind, block.left_out_rows, block.data,
        block.asked, block.answered
    FROM fcon.record_block AS block
    JOIN fcon.version AS version ON version.tenant_id = block.tenant_id AND version.id = block.version_id
    WHERE block.tenant_id = %(tenant_id)s AND version.tenant_id = %(tenant_id)s AND version.read_id = %(read_id)s
        AND version.state = 'open' AND (block.asked IS NULL OR block.asked >= %(asked)s)
"""
# Present in the read's slices, every slice of the dataset for a read of its whole slice, and settled
# before the list was asked for.
_SETTLED_BEFORE = """
    SELECT key FROM fcon.record_state
    WHERE tenant_id = %(tenant_id)s AND dataset_id = %(dataset_id)s
        AND (%(whole)s OR partition_id = ANY(%(partition_ids)s))
        AND is_present AND (answered IS NULL OR answered < %(list_asked)s)
"""
# Whether one of the slices is the dataset's whole slice, its values empty.
_WHOLE = """
    SELECT EXISTS (
        SELECT FROM fcon.partition WHERE tenant_id = %(tenant_id)s AND id = ANY(%(partition_ids)s) AND "values" = '{}'
    ) AS whole
"""


@dataclass(frozen=True)
class _Whole:
    """Whether a read covers the dataset's whole slice."""

    whole: bool


@dataclass
class Answers:
    """What a check's source said of the keys asked: found (still there), gone, or nothing for good."""

    found: set[str] = field(default_factory=set[str])
    gone: set[str] = field(default_factory=set[str])
    unanswered: set[str] = field(default_factory=set[str])

    def count(self) -> int:
        """How many keys have an answer stored, a lasting lack of one included."""
        return len(self.found) + len(self.gone) + len(self.unanswered)

    def add(self, other: Answers) -> None:
        """Adds the answers stored since."""
        self.found |= other.found
        self.gone |= other.gone
        self.unanswered |= other.unanswered

    def still_there(self, sample: int) -> int | None:
        """How many of the first `sample` answers, in hash order, found their record still there; None with fewer answers."""
        answered = self.found | self.gone
        if len(answered) < sample:
            return None
        return sum(key in self.found for key in hash_order(answered)[:sample])


def hash_order(keys: Iterable[str]) -> list[str]:
    """The keys in the order of their hash: the same order for the same keys, on any worker."""
    return sorted(keys, key=lambda key: hashlib.blake2b(key.encode(), digest_size=8).digest())


def _keys_of(block: StoredBlock, dataset: Dataset) -> tuple[list[str], list[str]]:
    """A block's keys listed (a key list's, or a records block's records) and its keys deleted (a records block's deletes).

    A changes-only version keeps a key list only for a dataset that notes every answer: elsewhere its
    records name what it listed.
    """
    if block.kind == "keys":
        return [key for key, _ in decode_keys(block.data)], []
    pairs = [(str(key), fingerprint) for key, fingerprint in decode_fingerprints(block.data, dataset.key_field)]
    return [key for key, found in pairs if found is not None], [key for key, found in pairs if found is None]


def missing_keys(tx: Transaction, dataset: Dataset, read_id: UUID, list_asked: int) -> list[str]:
    """The records the complete read `read_id` lacked and has no answer for yet, in hash order.

    What the read named is in every version of it: a record that moved to a slice the read found
    for the first time is listed in that slice's changes-only version (ADR 0061 point 1). What
    could be missing is only what its complete slices held: for a read complete over the whole
    slice, a read of the whole source, every slice of the dataset, one found after its slices were
    counted too.
    """
    versions = open_versions(tx, read_id)
    named: set[str] = set()
    for block in stored_blocks(tx, [version.id for version in versions]):
        listed, deleted = _keys_of(block, dataset)
        named.update(listed, deleted)
    complete = [each.partition_id for each in versions if each.kind == "complete"]
    whole = tx.fetch_one(_Whole, _WHOLE, {"partition_ids": complete})
    params = {
        "dataset_id": dataset.id,
        "partition_ids": complete,
        "whole": whole is not None and whole.whole,
        "list_asked": list_asked,
    }
    settled = tx.fetch_all(_Key, _SETTLED_BEFORE, params)
    return hash_order(each.key for each in settled if each.key not in named)


def answers_since(tx: Transaction, dataset: Dataset, read_id: UUID, asked: int) -> Answers:
    """The answers the read's blocks asked at `asked` or later hold, with every key noted as given none for good."""
    found = Answers()
    for block in tx.fetch_all(StoredBlock, _BLOCKS_SINCE, {"read_id": read_id, "asked": asked}):
        listed, deleted = _keys_of(block, dataset)
        if block.asked is None:
            found.unanswered.update(listed)
        else:
            found.found.update(listed)
            found.gone.update(deleted)
    return found
