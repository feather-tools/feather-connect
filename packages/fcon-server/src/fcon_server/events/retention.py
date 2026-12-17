"""Retention (events-and-readiness design decision 9, ADR 0039): the sweeper's job that empties whole days.

The scheduler's leader runs `run_retention` at most once an hour. For each day before today (UTC)
of each table split by day, oldest first:

- **record blocks**: the day is emptied only when no version with a block in it is still needed;
  `why_kept` says what keeps one. A slice whose snapshot base alone keeps its versions is compacted
  first, as of the newest commit of the day's versions, so the snapshot no longer reads the day;
  a slice with work outstanding is not, as that work may need its state at an earlier commit.
  The transaction that empties the day locks its versions' rows and holds off new pins of their
  datasets, then checks again; its sealed versions move to expired, each in its own tenant
  through the store's helper, with its audit record (ADR 0022); the version rows stay.
- **destinations' answers**: emptied once older than the longest `keep-answers` of the routes with
  answers in it, and none of its deliveries is being reversed.
- **the inbox**: emptied once no event in it waits and it is older than the longest `keep-events`
  of its datasets.

Then the ids taken once, older than their dataset's `keep-events` and whose event no longer waits,
and the task log lines, older than their flow's `keep-logs`, are deleted in batches of 10,000,
each batch its own transaction.

A day is emptied with `TRUNCATE` under a lock timeout of 2 s: a day still in use is left for the
next run. The scans read across tenants (`store.across_tenants`); every write is in the tenant of
the row found. A version kept past its time by a route that has not taken it is logged in the
first hour of each day (UTC), naming the route: the operator's sign of a stuck route.
"""

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import LiteralString
from uuid import UUID

from fcon_server.catalog.known_settings import Kind, length_of, setting_named
from fcon_server.data.snapshot import SnapshotError, compact, hold_off_pins
from fcon_server.delivery.routes import dataset_of
from fcon_server.store.across_tenants import AcrossTenants
from fcon_server.store.context import Context
from fcon_server.store.errors import StoreError
from fcon_server.store.ids import new_id
from fcon_server.store.migrate import DAYS_OF, day_of
from fcon_server.store.tables import VERSION
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.tenant import DEFAULT_TENANT

logger = logging.getLogger("fcon.retention")

RETENTION = "system:retention"  # who the job's changes are by
BATCH = 10_000  # rows deleted per transaction
# How long emptying a day waits for those reading it, before leaving it for the next run.
_LOCK_TIMEOUT = "SET LOCAL lock_timeout = '2s'"
STUCK_LOG_HOUR = 0  # the hour of the day (UTC) whose run logs the routes that have not taken a version

NOT_COVERED = "the snapshot still reads it"


@dataclass(frozen=True)
class StoredVersion:
    """A version with record blocks in a day, and everything that may still need them (`retention_day_versions`).

    `sealed_at` is when it was sealed (when it was made, for one never sealed); `routes_not_done`
    names the routes whose delivery of it is not done; `last_delivery_done_at` is when its last
    done delivery ended, None when none is; `keep_records` is its dataset's setting
    in force, None for the product's default; `uncovered_slices` are the slices whose snapshot
    base is below its commit, and `busy_slices` those of them with work outstanding (a delivery
    not done, an open hold, waiting record or set-aside record), which may need the slice's state
    at a commit a new base would no longer keep.
    """

    tenant_id: str
    id: UUID
    dataset_id: UUID
    partition_id: UUID
    state: str
    commit_number: int | None
    row_version: int
    sealed_at: datetime
    keep_records: str | None
    routes_not_done: list[str]
    last_delivery_done_at: datetime | None
    open_holds: int
    open_set_aside: int
    waiting_records: int
    is_pinned: bool
    uncovered_slices: list[UUID]
    busy_slices: list[UUID]

    def kept_until(self) -> datetime:
        """When its keep time ends: `keep-records` after its last delivery done, or after its seal when none is."""
        since = self.last_delivery_done_at or self.sealed_at
        return since + length_of(self.keep_records or setting_named(Kind.DATASET, "keep-records").default)


def why_kept(version: StoredVersion, now: datetime) -> str | None:
    """Why the version's records are still needed as of `now`; None when they may go (design decision 9).

    An open version is still being read. Only a sealed version is checked further: a cleaned-up,
    lost or expired one is read by nothing. A sealed one is needed while a route has not taken
    it, until its keep time has passed, while a hold, a set-aside record or a waiting record points
    to its records, while a pin of its dataset is at or above its commit, and while the snapshot of
    one of its slices still reads it; a slice with work outstanding is not compacted, so its
    snapshot keeps reading it. The first that holds is the answer.
    """
    if version.state == "open":
        return "it is still being read"
    if version.state != "sealed":
        return None
    keeps = (
        (bool(version.routes_not_done), f"{', '.join(version.routes_not_done)} has not taken it"),
        (now < version.kept_until(), "its keep time has not passed"),
        (version.open_holds > 0, "an open hold points to its records"),
        (version.open_set_aside > 0, "a set-aside record points to its records"),
        (version.waiting_records > 0, "a waiting record points to its records"),
        (version.is_pinned, "a snapshot pin is at or above its commit"),
        (bool(version.busy_slices), "work outstanding in its slice may need the state before a new snapshot"),
        (bool(version.uncovered_slices), NOT_COVERED),
    )
    return next((why for holds, why in keeps if holds), None)


@dataclass(frozen=True)
class _Partition:
    """A day partition, by its name."""

    name: str


@dataclass(frozen=True)
class _KeptBy:
    """A route with answers in a day, or a dataset with events in it: its keep time in force, and what waits for them.

    What waits is, for a route, its deliveries with answers in the day being reversed; for a
    dataset, its events in the day still waiting.
    """

    tenant_id: str
    entry_id: UUID
    keep: str | None
    waiting: int


@dataclass(frozen=True)
class _Old:
    """A dataset or flow with rows older than its keep time: the time before which they go."""

    tenant_id: str
    entry_id: UUID
    before: datetime


@dataclass(frozen=True)
class _Count:
    """How many rows a statement deleted."""

    count: int


def run_retention(store: Store) -> None:
    """Runs the job once, as of the store's clock: empties the days nothing needs, then deletes old rows."""
    now = store.clock.now()
    job = Context(tenant_id=DEFAULT_TENANT, actor=RETENTION, request_id=f"retention-{new_id()}")
    for day in _past_days(store, job, "record_block", now):
        _empty_record_day(store, job, day, now)
    for table, kind in (("delivery_answer", Kind.ROUTE), ("inbox_event", Kind.DATASET)):
        for day in _past_days(store, job, table, now):
            if _keep_time_ended(store, job, day, now, kind):
                _empty_day(store, job, table, day)
    _delete_old(store, job, now, Kind.DATASET)
    _delete_old(store, job, now, Kind.FLOW)


def _past_days(store: Store, job: Context, table: str, now: datetime) -> list[date]:
    """The days of the table split by day before the clock's day (UTC), oldest first."""
    with store.transaction(job) as tx:
        found = tx.fetch_all(_Partition, DAYS_OF, {"parent": f"fcon.{table}"})
    today = now.astimezone(UTC).date()
    return [day for day in (day_of(table, each.name) for each in found) if day < today]


def _bounds(day: date) -> dict[str, datetime]:
    """The day's start and end, in UTC, as the day scans' parameters."""
    starts = datetime.combine(day, time(), tzinfo=UTC)
    return {"starts": starts, "ends": starts + timedelta(days=1)}


# -- record blocks ------------------------------------------------------------------------------------


def _empty_record_day(store: Store, job: Context, day: date, now: datetime) -> None:
    """Empties the day's record blocks if nothing needs them, expiring their versions; else logs the stuck routes."""
    with store.transaction(job) as tx:
        versions = tx.fetch_across_tenants(StoredVersion, "retention_day_versions", _bounds(day))
    if not versions:
        return
    if all(why_kept(version, now) in (None, NOT_COVERED) for version in versions):
        _compact(store, job, versions)
    try:
        with store.transaction(job) as tx:
            tx.execute(_LOCK_TIMEOUT)
            _lock(tx, versions)
            _hold_off_pins(tx, versions)
            versions = tx.fetch_across_tenants(StoredVersion, "retention_day_versions", _bounds(day))
            if any(why_kept(version, now) is not None for version in versions):
                _log_stuck_routes(day, versions, now)
                return
            for version in versions:
                if version.state == "sealed":
                    tx.for_tenant(version.tenant_id).update(
                        VERSION, {"id": version.id}, {"state": "expired"}, version.row_version
                    )
            tx.empty_day("record_block", day)
    except StoreError:
        logger.warning("the record blocks of %s are in use; they are tried again at the next run", day)
        return
    logger.info("emptied the record blocks of %s; %d versions expired", day, len(versions))


def _compact(store: Store, job: Context, versions: Sequence[StoredVersion]) -> None:
    """Builds a snapshot base of each slice that still reads one of the versions, so it no longer does.

    The base is as of the newest commit of the day's versions of its dataset, never the dataset's
    last: a version sealed since the day was scanned stays above the base, and the state just
    before it stays readable for its delivery. A slice that cannot be compacted (a version of it
    lost, a dataset no longer in the catalog) is logged; the day stays until it can.
    """
    newest: dict[tuple[str, UUID], int] = {}
    for each in versions:
        key = (each.tenant_id, each.dataset_id)
        newest[key] = max(newest.get(key, 0), each.commit_number or 0)
    slices = sorted(
        {(each.tenant_id, each.dataset_id, slice_id) for each in versions for slice_id in each.uncovered_slices}
    )
    for tenant_id, dataset_id, slice_id in slices:
        tenant = replace(job, tenant_id=tenant_id)
        try:
            with store.transaction(tenant) as tx:
                dataset = dataset_of(tx, dataset_id)
            compact(store, tenant, dataset, slice_id, commit_number=newest[tenant_id, dataset_id])
        except (SnapshotError, StoreError, LookupError) as err:
            logger.warning("slice %s cannot be compacted, so its versions' days are kept: %s", slice_id, err)


_LOCK_VERSIONS = """
    SELECT id FROM fcon.version WHERE tenant_id = %(tenant_id)s AND id = ANY(%(ids)s) ORDER BY id FOR UPDATE
"""


@dataclass(frozen=True)
class _Id:
    """A row's id."""

    id: UUID


def _lock(tx: Transaction, versions: Iterable[StoredVersion]) -> None:
    """Locks the versions' rows, tenant then id (convention 13), so none is replayed or changed while its day goes."""
    by_tenant: dict[str, list[UUID]] = {}
    for version in versions:
        by_tenant.setdefault(version.tenant_id, []).append(version.id)
    for tenant_id in sorted(by_tenant):
        tx.for_tenant(tenant_id).fetch_all(_Id, _LOCK_VERSIONS, {"ids": by_tenant[tenant_id]})


def _hold_off_pins(tx: Transaction, versions: Iterable[StoredVersion]) -> None:
    """Holds off new pins of the versions' datasets, tenant then dataset, until the day is emptied.

    Taken after the versions' rows, as a replay locks its version before it pins: a pin being
    taken is waited for, so the last check sees it.
    """
    for tenant_id, dataset_id in sorted({(version.tenant_id, version.dataset_id) for version in versions}):
        hold_off_pins(tx.for_tenant(tenant_id), dataset_id)


def _log_stuck_routes(day: date, versions: Iterable[StoredVersion], now: datetime) -> None:
    """Logs, in the first hour of the day, each version past its keep time that a route has not taken, naming it."""
    if now.astimezone(UTC).hour != STUCK_LOG_HOUR:
        return
    for version in versions:
        if version.routes_not_done and now >= version.kept_until():
            logger.warning(
                "version %s of tenant %s is kept past its time, its records of %s with it: %s has not taken it",
                version.id,
                version.tenant_id,
                day,
                ", ".join(version.routes_not_done),
            )


# -- answers and the inbox ---------------------------------------------------------------------------

_DAY_SCANS: dict[Kind, AcrossTenants] = {Kind.ROUTE: "retention_day_routes", Kind.DATASET: "retention_day_datasets"}
_KEEP_SETTING = {Kind.ROUTE: "keep-answers", Kind.DATASET: "keep-events"}


def _keep_time_ended(store: Store, job: Context, day: date, now: datetime, kind: Kind) -> bool:
    """Whether the day of answers (`kind` route) or events (dataset) may go.

    It may once it is older than the longest keep time of the routes or datasets with rows in it,
    and nothing waits for its rows: no delivery with answers in it is being reversed, no event in
    it waits. A day with no row has nothing to empty.
    """
    with store.transaction(job) as tx:
        kept_by = tx.fetch_across_tenants(_KeptBy, _DAY_SCANS[kind], _bounds(day))
    if not kept_by or any(each.waiting for each in kept_by):
        return False
    default = setting_named(kind, _KEEP_SETTING[kind]).default
    longest = max(length_of(each.keep or default) for each in kept_by)
    return now >= _bounds(day)["ends"] + longest


def _empty_day(store: Store, job: Context, table: str, day: date) -> None:
    """Empties the day of the table; a day in use is left for the next run."""
    try:
        with store.transaction(job) as tx:
            tx.execute(_LOCK_TIMEOUT)
            tx.empty_day(table, day)
    except StoreError:
        logger.warning("the day %s of %s is in use; it is tried again at the next run", day, table)
        return
    logger.info("emptied the day %s of %s", day, table)


# -- ids taken once and task log lines, deleted in batches --------------------------------------------

_TAKEN_IDS = """
    WITH gone AS (
        DELETE FROM fcon.inbox_event_id
        WHERE tenant_id = %(tenant_id)s AND dataset_id = %(entry_id)s AND event_id IN (
            SELECT event_id FROM fcon.inbox_event_id
            WHERE tenant_id = %(tenant_id)s AND dataset_id = %(entry_id)s AND created_at < %(before)s
                AND event_id NOT IN (
                    SELECT event_id FROM fcon.inbox_event
                    WHERE tenant_id = %(tenant_id)s AND dataset_id = %(entry_id)s AND state = 'waiting'
                )
            LIMIT %(batch)s
        )
        RETURNING 1
    )
    SELECT count(*) AS count FROM gone
"""

_LOG_LINES = """
    WITH gone AS (
        DELETE FROM fcon.task_log_line
        WHERE tenant_id = %(tenant_id)s AND id IN (
            SELECT line.id FROM fcon.task_log_line AS line
            JOIN fcon.task AS task ON task.tenant_id = %(tenant_id)s AND task.id = line.task_id
            WHERE line.tenant_id = %(tenant_id)s AND task.flow_id = %(entry_id)s AND line.created_at < %(before)s
            LIMIT %(batch)s
        )
        RETURNING 1
    )
    SELECT count(*) AS count FROM gone
"""

# What is deleted in batches: of a dataset, its ids taken once, by its keep-events, but never
# while their event waits (the id still refuses it sent again); of a flow, its tasks' log lines,
# by its keep-logs.
_OLD_ROWS: dict[Kind, tuple[str, LiteralString]] = {
    Kind.DATASET: ("keep-events", _TAKEN_IDS),
    Kind.FLOW: ("keep-logs", _LOG_LINES),
}


def _delete_old(store: Store, job: Context, now: datetime, kind: Kind) -> None:
    """Deletes the old rows of each dataset or flow (`kind`) that has some, in batches of BATCH in its own tenant."""
    setting, delete = _OLD_ROWS[kind]
    scan = {"kind": kind.value, "setting": setting, "default": setting_named(kind, setting).default, "now": now}
    with store.transaction(job) as tx:
        found = tx.fetch_across_tenants(_Old, "retention_old_rows", scan)
    for old in found:
        params = {"entry_id": old.entry_id, "before": old.before, "batch": BATCH}
        deleted = BATCH
        while deleted == BATCH:
            with store.transaction(replace(job, tenant_id=old.tenant_id)) as tx:
                deleted = tx.fetch_all(_Count, delete, params)[0].count
