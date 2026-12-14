"""The seal task's barrier (#42 round 3): what a claimed seal task is told about the reads of its run.

The claim takes a seal task only once every read task of its run and slice has ended (`across_tenants`'s
claim). The worker's supervisor (#45) then asks `reads_to_seal`, in the seal task's transaction,
which of the reads of its slice are done and whether any failed (a run of every row of a table
has a read and a seal per slice, each slice sealed apart, #94): sealing (#35) seals the done ones, and
decides deletes only when none failed.
"""

from dataclasses import dataclass
from uuid import UUID

from fcon_server.engine.claims import ClaimedTask
from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class SealReads:
    """The reads of a seal task's run and slice: the ids of the done ones, in id order, and whether any failed."""

    done: tuple[UUID, ...]
    is_any_failed: bool


@dataclass(frozen=True)
class _Read:
    """A read task of the run: its id and state."""

    id: UUID
    state: str


_READS = """
    SELECT id, state FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND run_id = %(run_id)s AND kind = 'read' AND partition_id = %(partition_id)s
    ORDER BY id
"""


def reads_to_seal(tx: Transaction, claimed: ClaimedTask) -> SealReads:
    """The reads of the claimed seal task's run and slice: which are done, and whether any failed.

    A cancelled read is neither: it is not sealed, and does not count as failed.
    """
    reads = tx.fetch_all(_Read, _READS, {"run_id": claimed.run_id, "partition_id": claimed.partition_id})
    return SealReads(
        done=tuple(read.id for read in reads if read.state == "done"),
        is_any_failed=any(read.state == "failed" for read in reads),
    )
