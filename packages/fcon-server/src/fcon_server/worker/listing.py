"""The list of workers (engine-workers, design decisions 5 and 6): for `fcon workers` and the workers page.

Workers not stopped, each shown as gone once silent for `GONE_AFTER` by the database's clock
(ADR 0029); the work waiting to run, counted by kind (engine-tasks, decision 1); and the package
versions that waiting reads, deliveries and hosted seals need and no live worker hosts, so an operator sees
why that work waits. A task's package is its flow's, from the catalog: a deliver task's flow is
its route's. And the server scheduling, if one holds the leader lock (scheduler design decision 1).
Each worker says how it runs its package hosts (host-isolation, decision 7); `hosts_unisolated`
tells the dashboard's shell whether a live worker runs them unisolated (decision 8).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import cast
from uuid import UUID

from fcon_server.engine.leader import Scheduling, scheduling
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Action, Caller, require
from fcon_server.worker.heartbeats import Hosted

GONE_AFTER = timedelta(seconds=30)  # three heartbeats of 10 s missed (#42 round 3)
KINDS = ("plan", "read", "seal", "deliver")  # the kinds of work a worker runs, each counted when waiting


@dataclass(frozen=True)
class ListedWorker:
    """A worker as the list shows it: what it runs and hosts, when last heard from, and whether it is gone."""

    id: UUID
    code_version: str
    hosts: tuple[Hosted, ...]
    last_heard_at: datetime
    is_gone: bool
    isolation: str | None = None  # isolated, unisolated or development; None for a worker of an earlier release


@dataclass(frozen=True)
class WorkerListing:
    """The workers not stopped, the waiting work by kind, and the versions waiting work needs that no live worker hosts.

    `waiting` counts the tasks queued or waiting of each of `KINDS`, every kind named;
    `scheduling` is the server scheduling, or None when none does.
    """

    workers: tuple[ListedWorker, ...]
    unhosted: tuple[Hosted, ...]
    waiting: Mapping[str, int]
    scheduling: Scheduling | None


@dataclass(frozen=True)
class _Worker:
    """A worker's row as the list's query reads it."""

    id: UUID
    code_version: str
    hosts: object
    last_heard_at: datetime
    is_gone: bool
    isolation: str | None


_WORKERS = """
    SELECT id, code_version, hosts, last_heard_at, last_heard_at < statement_timestamp() - %(gone_after)s AS is_gone,
        isolation
    FROM fcon.worker
    WHERE tenant_id = %(tenant_id)s AND stopped_at IS NULL
    ORDER BY started_at, id
"""


# Waiting reads', deliveries' and hosted seals' package versions with no live worker (heard from within GONE_AFTER) hosting them.
_UNHOSTED = """
    SELECT DISTINCT flow.package, task.package_version AS version
    FROM fcon.task AS task
    JOIN fcon.catalog_entry AS flow ON flow.tenant_id = task.tenant_id AND flow.id = task.flow_id
    WHERE task.tenant_id = %(tenant_id)s AND flow.tenant_id = %(tenant_id)s
        AND (task.kind IN ('read', 'deliver') OR task.kind = 'seal' AND task.is_hosted)
        AND task.state IN ('queued', 'waiting')
        AND NOT EXISTS (
            SELECT FROM fcon.worker AS worker, jsonb_array_elements(worker.hosts) AS host
            WHERE worker.tenant_id = %(tenant_id)s AND worker.stopped_at IS NULL
                AND worker.last_heard_at >= statement_timestamp() - %(gone_after)s
                AND host ->> 'package' = flow.package AND host ->> 'version' = task.package_version
        )
    ORDER BY 1, 2
"""


@dataclass(frozen=True)
class _Waiting:
    """How many tasks of a kind wait to run."""

    kind: str
    count: int


_WAITING = """
    SELECT kind, count(*) AS count FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND state IN ('queued', 'waiting')
    GROUP BY kind
"""


def unhosted_words(version: Hosted) -> str:
    """What the list says of a package version waiting work needs and no live worker hosts, for the command and the page."""
    return f"no worker hosts {version.package} {version.version}, which waiting work needs"


def _hosted(hosts: object) -> tuple[Hosted, ...]:
    """The package versions in a row's `hosts`, as the heartbeat wrote them."""
    return tuple(Hosted(each["package"], each["version"]) for each in cast(list[dict[str, str]], hosts))


def list_workers(store: Store, caller: Caller) -> WorkerListing:
    """The workers not stopped, oldest first, the waiting work, the versions no live worker hosts, and who schedules.

    For anyone who may see the overview.
    """
    require(store, caller, Action.SEE_OVERVIEW)
    with store.transaction(caller.context) as tx:
        rows = tx.fetch_all(_Worker, _WORKERS, {"gone_after": GONE_AFTER})
        unhosted = tx.fetch_all(Hosted, _UNHOSTED, {"gone_after": GONE_AFTER})
        counted = {row.kind: row.count for row in tx.fetch_all(_Waiting, _WAITING, {})}
        scheduler = scheduling(tx)
    workers = (
        ListedWorker(row.id, row.code_version, _hosted(row.hosts), row.last_heard_at, row.is_gone, row.isolation)
        for row in rows
    )
    waiting = {kind: counted.get(kind, 0) for kind in KINDS}
    return WorkerListing(tuple(workers), tuple(unhosted), waiting, scheduler)


@dataclass(frozen=True)
class _Unisolated:
    """Whether some live worker runs its hosts unisolated."""

    unisolated: bool


_UNISOLATED = """
    SELECT EXISTS (
        SELECT FROM fcon.worker
        WHERE tenant_id = %(tenant_id)s AND stopped_at IS NULL AND isolation = 'unisolated'
            AND last_heard_at >= statement_timestamp() - %(gone_after)s
    ) AS unisolated
"""


def hosts_unisolated(store: Store, caller: Caller) -> bool:
    """Whether a live worker of the tenant (heard from within `GONE_AFTER`) runs its package hosts unisolated.

    For an operator or above, who can do something about it (host-isolation, decision 8).
    """
    require(store, caller, Action.SEE_HOST_ISOLATION)
    with store.transaction(caller.context) as tx:
        found = tx.fetch_one(_Unisolated, _UNISOLATED, {"gone_after": GONE_AFTER})
    return found is not None and found.unisolated
