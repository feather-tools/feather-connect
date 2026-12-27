"""A complete read that says its own deletes, for tests that set up a record gone (newest-version-wins, decision 7).

A seal infers no delete from what a complete read left out: only a "gone" the source said deletes.
A read of a whole file is the whole source, so a record it lacks is not there and the reader says
the delete itself, as `fcon data read` in full does. Tests that bring a record's removal about that
way go through `seal_whole`.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from fcon_sdk.core.keys import record_key
from fcon_server.data.reading import Read
from fcon_server.data.sealing import SliceResult
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store


@dataclass(frozen=True)
class _Key:
    key: str


_PRESENT = """
    SELECT s.key FROM fcon.record_state s
    JOIN fcon.version v ON v.tenant_id = s.tenant_id AND v.partition_id = s.partition_id
    WHERE s.tenant_id = %(tenant_id)s AND v.tenant_id = %(tenant_id)s AND v.read_id = %(read_id)s
        AND v.state = 'open' AND v.kind = 'complete' AND s.dataset_id = %(dataset_id)s AND s.is_present
"""


def seal_whole(store: Store, tenant: Context, read: Read, records: Sequence[Mapping[str, object]]) -> list[SliceResult]:
    """Adds the records, says a delete of each present record of the read's complete slices it lacks, and seals."""
    read.add(records)
    listed = {record_key(each, read.dataset.key_field) for each in records}
    with store.transaction(tenant) as tx:
        present = tx.fetch_all(_Key, _PRESENT, {"read_id": read.read_id, "dataset_id": read.dataset.id})
    read.add_deletes(sorted({each.key for each in present} - listed))
    return read.seal()
