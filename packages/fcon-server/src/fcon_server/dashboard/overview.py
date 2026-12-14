"""The overview's first cut (R7.1; basic-dashboard): failed runs, workers, waiting work and holds.

Runs that failed in the last 24 hours, counted, and the latest of them listed; workers alive of
those not stopped, and the waiting work by kind, as `fcon workers` gives them
(`fcon_server.worker.listing`); and the deliveries on hold, waiting for an approver. Times come
from the caller's clock, never the database's.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from fcon_server.store.transaction import Store
from fcon_server.users.rights import Action, Caller, require
from fcon_server.worker.listing import list_workers

FAILED_WITHIN = timedelta(hours=24)
FAILED_LISTED = 10  # failed runs the overview lists


@dataclass(frozen=True)
class FailedRun:
    """A run that failed lately: its flow and when it failed."""

    id: UUID
    flow: str
    failed_at: datetime


@dataclass(frozen=True)
class Overview:
    """What the overview counts and lists; `waiting` counts the tasks waiting of each kind, every kind named."""

    failed_runs: int
    failed_lately: tuple[FailedRun, ...]
    workers_alive: int
    workers_all: int
    waiting: Mapping[str, int]
    on_hold: int

    @property
    def waiting_total(self) -> int:
        """The tasks waiting, of every kind."""
        return sum(self.waiting.values())


@dataclass(frozen=True)
class _Count:
    """A count."""

    count: int


_FAILED_COUNT = """
    SELECT count(*) AS count FROM fcon.run
    WHERE tenant_id = %(tenant_id)s AND state = 'failed' AND updated_at >= %(since)s
"""
_FAILED_LATELY = """
    SELECT r.id, e.name AS flow, r.updated_at AS failed_at
    FROM fcon.run r
    JOIN fcon.catalog_entry e ON e.tenant_id = %(tenant_id)s AND e.id = r.flow_id
    WHERE r.tenant_id = %(tenant_id)s AND r.state = 'failed' AND r.updated_at >= %(since)s
    ORDER BY r.updated_at DESC, r.id DESC
    LIMIT %(limit)s
"""
_ON_HOLD = """
    SELECT count(*) AS count FROM fcon.hold
    WHERE tenant_id = %(tenant_id)s AND kind = 'delivery' AND state = 'waiting'
"""


def overview(store: Store, caller: Caller, now: datetime) -> Overview:
    """The overview as of `now`, for anyone who may see it."""
    require(store, caller, Action.SEE_OVERVIEW)
    workers = list_workers(store, caller)
    since = now - FAILED_WITHIN
    with store.transaction(caller.context) as tx:
        failed = tx.fetch_one(_Count, _FAILED_COUNT, {"since": since})
        lately = tx.fetch_all(FailedRun, _FAILED_LATELY, {"since": since, "limit": FAILED_LISTED})
        held = tx.fetch_one(_Count, _ON_HOLD)
    return Overview(
        failed_runs=failed.count if failed else 0,
        failed_lately=tuple(lately),
        workers_alive=sum(1 for worker in workers.workers if not worker.is_gone),
        workers_all=len(workers.workers),
        waiting=workers.waiting,
        on_hold=held.count if held else 0,
    )
