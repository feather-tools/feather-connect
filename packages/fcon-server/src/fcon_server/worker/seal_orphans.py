"""Reads left open by hosted event seals that no longer run (events-and-readiness, decision 4; webhooks review 3).

A hosted seal task holds its slice by an open version under its own id. One that failed, was
cancelled or was returned with its read open would hold the slice for good: the next read of the
slice it holds back cleans such reads up, whatever their way, and gives back the events they held,
before taking the slice. Its own way's read waits for it (newest-version-wins, decision 5), and so
does a read of any way once the dataset takes no events by key (#207): with no fetch to come, a
fetch left open would otherwise hold every poll back for good (convention 19).
"""

import logging
from dataclasses import dataclass
from uuid import UUID

from fcon_server.data.reading import clean_up_in
from fcon_server.events.claims import release_events
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

log = logging.getLogger("fcon.worker")


@dataclass(frozen=True)
class _Orphan:
    """A read left open by a hosted seal task of the slice that no longer runs, and the token of its last claim."""

    read_id: UUID
    claim_token: UUID | None


# The slice's open versions held by a hosted seal task not claimed now: it failed, or was cancelled
# or returned, with its read open. Only one event seal of a slice runs at a time, so nothing else holds them.
# The task is locked, so one being claimed again is waited for and then left out, and none is
# claimed while its read is cleaned up (review F1).
_ORPHANS = """
    SELECT version.read_id, task.claim_token FROM fcon.version AS version
    JOIN fcon.task AS task ON task.tenant_id = version.tenant_id AND task.id = version.read_id
    WHERE version.tenant_id = %(tenant_id)s AND task.tenant_id = %(tenant_id)s
        AND version.partition_id = %(partition_id)s AND version.state = 'open'
        AND task.kind = 'seal' AND task.is_hosted AND task.state <> 'claimed'
    FOR UPDATE OF task
"""


def clean_up_seal_orphans(store: Store, context: Context, partition_id: UUID) -> bool:
    """Cleans up the reads, of any way, the hosted seal tasks of the slice left open, gives back the events they held; whether any."""
    with store.transaction(context) as tx:
        found = tx.fetch_all(_Orphan, _ORPHANS, {"partition_id": partition_id})
        for orphan in found:
            clean_up_in(tx, orphan.read_id)
            release_events(tx, partition_id, orphan.claim_token)
    for orphan in found:
        log.info(
            "seal task %s of tenant %s, which no longer runs, held slice %s open: cleaned up",
            orphan.read_id,
            context.tenant_id,
            partition_id,
        )
    return bool(found)
