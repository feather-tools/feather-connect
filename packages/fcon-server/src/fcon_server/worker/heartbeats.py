"""A worker's row in `fcon.worker`: written when it starts, moved by its heartbeat, closed when it stops (decision 6).

The supervisor calls these; the list of workers (`listing`) reads the rows. A heartbeat and a stop
move only their own columns, by the database's clock (ADR 0029), without an audit record, as a
lease's renewal does: they are no edit a person makes.
"""

from dataclasses import dataclass, replace
from uuid import UUID

from psycopg.types.json import Jsonb

from fcon_server.hosting.process import Mode
from fcon_server.store.context import Context
from fcon_server.store.tables import WORKER
from fcon_server.store.transaction import Store


@dataclass(frozen=True)
class Hosted:
    """A package version a worker hosts: its package's name and its version."""

    package: str
    version: str


def hosts_json(hosted: tuple[Hosted, ...]) -> Jsonb:
    """The hosted package versions as the row's `hosts` holds them: a list of {"package", "version"}."""
    return Jsonb([{"package": each.package, "version": each.version} for each in hosted])


# Workers stopped or silent for a week are history no list shows: removed so the table stays small.
_REMOVE_OLD = """
    DELETE FROM fcon.worker
    WHERE tenant_id = %(tenant_id)s AND last_heard_at < statement_timestamp() - interval '7 days'
"""


UNISOLATED_REASON = "package hosts run unisolated (FCON_HOSTS_UNISOLATED)"


def start_worker(
    store: Store, context: Context, code_version: str, hosted: tuple[Hosted, ...], isolation: Mode = "development"
) -> UUID:
    """Adds the row of a worker starting now, running the product's `code_version`, and gives its id.

    The row says how it runs its package hosts (`isolation`; host-isolation, decision 7); when
    unisolated on purpose, its audit record gives that as its reason. The tenant's workers last
    heard from over a week ago, stopped or gone, are removed first.
    """
    reason = UNISOLATED_REASON if isolation == "unisolated" else context.reason
    with store.transaction(replace(context, reason=reason)) as tx:
        tx.execute(_REMOVE_OLD)
        values = {
            "code_version": code_version,
            "hosts": hosts_json(hosted),
            "started_at": tx.now(),
            "isolation": isolation,
        }
        key = tx.insert(WORKER, values)
    return UUID(str(key["id"]))


# Only when it was last heard from, and what it hosts, move: no new row version, no audit record (see above).
_BEAT = """
    UPDATE fcon.worker SET last_heard_at = statement_timestamp(), hosts = coalesce(%(hosts)s, hosts)
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""


def beat(store: Store, context: Context, worker_id: UUID, hosted: tuple[Hosted, ...] | None = None) -> None:
    """Marks the worker as heard from now, by the database's clock, with the versions it `hosted` now when given.

    In a short transaction of its own. A worker's hosted versions change as switches take effect
    (package-switch, design decision 2).
    """
    with store.transaction(context) as tx:
        tx.execute(_BEAT, {"id": worker_id, "hosts": None if hosted is None else hosts_json(hosted)})


_STOP = """
    UPDATE fcon.worker SET stopped_at = statement_timestamp()
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""


def stop_worker(store: Store, context: Context, worker_id: UUID) -> None:
    """Marks the worker as stopped cleanly now: the list of workers leaves it out."""
    with store.transaction(context) as tx:
        tx.execute(_STOP, {"id": worker_id})
