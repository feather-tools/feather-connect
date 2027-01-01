"""Test support run with the workspace's Python, never imported by the suite:
the engine's work a scenario needs that no command makes, and the
records a read stored, which only the product's block format can decode.

    uv run --project <repo> python acceptance-tests/support/engine_work.py <what>

reads one JSON object on its standard input and prints one on its standard
output. `queue-read` adds a run of a dataset's flow and a read task of the
dataset's whole partition on a package version, through the engine's own
functions (`add_run`, `start_run`, `add_task`, `ensure_partition`), in the
default tenant, as the scheduler will. `queue-run` adds a run of a flow,
started by hand and waiting, with its plan task on a package version
(`add_run`, `add_task`), not before `delay_s` seconds when given: the worker takes it from there. Given `"comparison": true`
it is a run of the dataset's full comparison (#207). `past-start` adds a start of a flow
on its schedule, hours before the top of this hour, recorded skipped as an earlier leader would
have written it (`add_run`): the scheduler's timetable resumes after it; given `"comparison": true`
it is a start of the dataset's full comparison, whose timetable is counted apart (#207). `stored` gives the
records in the dataset's open versions: read, not yet sealed (or, given
`"state": "sealed"`, in its sealed versions: a run that ended sealed its read). For a table of
slices (#94): `past-slice-start` adds a start of one slice of a flow on its row's schedule at a
given time, recorded skipped as an earlier leader would have written it (`add_run` with the
run's slice); `sealed-by-slice` gives the records of the dataset's sealed versions by the value
of the table's field in their slice.

For the server commands: `ended-read` adds a run of a flow with a read task,
claimed and ended done or failed, as a worker would (`claim`, `finish`,
`fail`); `failed-delivery` adds a deliver task, claimed and failed with a
lasting error, naming a starting delivery of a package of its own (a task's
delivery must exist, #36); `waiting-delivery` reads and seals one record of a dataset, so a
route has a delivery waiting, its task not before a given time; `operator-value` gives a catalog entry an operator's value of a
connector's setting through the store's helper, with its audit record, as no
command takes a connector's setting yet; `waiting-holds` adds holds waiting, each of a starting delivery of a
package of its own held whole, so an approver has many to page through.

For the run-monitoring scenarios (basic-dashboard), in the default tenant unless said:
`clean-engine` removes the tenant's log lines, attempts, tasks, runs and workers, so a scenario's
numbers are exactly what it made; `flow-run` adds a run of a flow named exactly as asked (an entry of
the package "monitoring"), in a state, started and last moved minutes ago (times forced by SQL,
as the engine stamps them with its own clock); `run-state` moves a run to another state;
`task` adds a task of a run and plays its attempts through the engine (`claim`, `retry`,
`finish`, `fail`), each attempt optionally logging lines through the product's own `PackageLog`
with a `TaskLogLines` keeper and a `Redactor` holding the task's secret; `records` stores a
read's records as the product's block format, in a version the read wrote; `live-worker`
starts a worker and beats, running its hosts as asked (host-isolation); `stopped-worker` stops it; `waiting-reads` adds a run with queued reads; `other-tenant-run`
adds a tenant of its own and a run there.

For the package-registry scenarios: `fill-registry` adds a stored file, complete, of as many bytes
as the tenant's quota still allows, through the store's helper (a file only counted, no chunk
written), so the registry holds as much as its quota allows; `sweep-uploads` runs the sweeper's
job that removes uploads left incomplete for a day (`remove_incomplete_uploads`) once.
"""

import faulthandler
import hashlib
import json
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from fcon_sdk.boundary.frames import Frame
from fcon_sdk.boundary.secrets import Redactor

from fcon_server.data.blocks import BlockRecord, decode_records, encode_records
from fcon_server.data.partitions import ensure_partition, parse_scheme
from fcon_server.data.reading import start_read
from fcon_server.data.versions import Dataset
from fcon_server.engine.attempts import LastingError, PassingError, fail, finish, retry
from fcon_server.engine.claims import claim
from fcon_server.engine.runs import NewRun, add_run, start_run
from fcon_server.engine.sweeper import remove_incomplete_uploads
from fcon_server.engine.settings import default_settings
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.pool import OneConnectionEach
from fcon_server.hosting.session import PackageLog
from fcon_server.registry.limits import lock_and_measure
from fcon_server.store.tables import (
    CATALOG_DEFINITION,
    CATALOG_ENTRY,
    DELIVERY,
    HOLD,
    OPERATOR_SETTING,
    PACKAGE_VERSION,
    PARTITION,
    STORED_FILE,
    TENANT,
    VERSION,
)
from fcon_server.worker.heartbeats import Hosted, beat, start_worker, stop_worker
from fcon_server.worker.log_lines import TaskLogLines
from fcon_server.store.transaction import Store
from fcon_server.users.tenant import DEFAULT_TENANT


@dataclass(frozen=True)
class _Id:
    """A catalog entry's id."""

    id: UUID


@dataclass(frozen=True)
class _Data:
    """A block's bytes."""

    data: bytes


_ENTRY = """
    SELECT id FROM fcon.catalog_entry
    WHERE tenant_id = %(tenant_id)s AND name = %(name)s AND kind = %(kind)s
"""

_NAMED = """
    SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND name = %(name)s
"""

_BLOCKS_IN_STATE = """
    SELECT block.data FROM fcon.record_block AS block
    JOIN fcon.version AS version ON version.tenant_id = block.tenant_id AND version.id = block.version_id
    JOIN fcon.catalog_entry AS dataset ON dataset.tenant_id = version.tenant_id AND dataset.id = version.dataset_id
    WHERE block.tenant_id = %(tenant_id)s AND version.tenant_id = %(tenant_id)s
        AND dataset.tenant_id = %(tenant_id)s AND dataset.name = %(name)s AND dataset.kind = 'dataset'
        AND version.state = %(state)s AND block.kind = 'records'
    ORDER BY version.id, block.number
"""


def _entry_id(tx, package, local_name, kind):
    """The id of the catalog entry of that kind named `<package>.<local_name>`."""
    name = "%s.%s" % (package, local_name)
    rows = tx.fetch_all(_Id, _ENTRY, {"name": name, "kind": kind})
    if len(rows) != 1:
        raise SystemExit("expected the %s %s in the catalog, found %d" % (kind, name, len(rows)))
    return rows[0].id


def queue_read(store, context, asked):
    """A run of the dataset's flow, started, with a read of the dataset's whole partition on the version."""
    with store.transaction(context) as tx:
        flow_id = _entry_id(tx, asked["package"], asked["flow"], "flow")
        dataset_id = _entry_id(tx, asked["package"], asked["dataset"], "dataset")
        run_id = add_run(tx, NewRun(flow_id=flow_id, started_by="backfill"))
        start_run(tx, run_id)
        partition = ensure_partition(tx, dataset_id, parse_scheme(""), {})
        task_id = add_task(tx, NewTask(kind="read", flow_id=flow_id, package_version=asked["version"],
                                       run_id=run_id, partition_id=partition.id))  # fmt: skip
    return {"task_id": str(task_id), "run_id": str(run_id)}


def queue_run(store, context, asked):
    """A run of the flow, started by hand and queued, with its plan task on the version, not before `delay_s` seconds
    from now (0 unless given); a run of the dataset's full comparison when `comparison` is true, as the scheduler
    starts one (several-triggers, #207)."""
    delay = timedelta(seconds=asked.get("delay_s", 0))
    comparison = {"is_comparison": True} if asked.get("comparison") else {}
    with store.transaction(context) as tx:
        flow_id = _entry_id(tx, asked["package"], asked["flow"], "flow")
        run_id = add_run(tx, NewRun(flow_id=flow_id, started_by="hand", start_key=str(uuid4()), **comparison))
        task_id = add_task(tx, NewTask(kind="plan", flow_id=flow_id, package_version=asked["version"], run_id=run_id,
                                       delay=delay))  # fmt: skip
    return {"run_id": str(run_id), "task_id": str(task_id)}


def past_start(store, context, asked):
    """A start of the flow on its schedule at the top of the hour `hours_ago` hours back, recorded skipped saying
    `reason`, as an earlier leader would have written it; a start of the dataset's full comparison when
    `comparison` is true (#207)."""
    hour = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    scheduled_at = hour - timedelta(hours=asked["hours_ago"])
    with store.transaction(context) as tx:
        flow_id = _entry_id(tx, asked["package"], asked["flow"], "flow")
        run_id = add_run(tx, NewRun(flow_id=flow_id, started_by="schedule", scheduled_at=scheduled_at,
                                    skip_reason=asked["reason"],
                                    is_comparison=bool(asked.get("comparison"))))  # fmt: skip
    return {"run_id": str(run_id), "scheduled_at": scheduled_at.isoformat()}


def past_slice_start(store, context, asked):
    """A start of one slice of the flow on its schedule at `scheduled_at`, recorded skipped saying `reason`, as an
    earlier leader would have written it: that slice's timetable resumes after it."""
    scheduled_at = datetime.fromisoformat(asked["scheduled_at"])
    with store.transaction(context) as tx:
        flow_id = _entry_id(tx, asked["package"], asked["flow"], "flow")
        run_id = add_run(tx, NewRun(flow_id=flow_id, started_by="schedule", scheduled_at=scheduled_at,
                                    skip_reason=asked["reason"], slice=asked["slice"]))  # fmt: skip
    return {"run_id": str(run_id)}


_SEALED_BLOCKS = """
    SELECT part."values" ->> %(field)s AS slice, block.data FROM fcon.record_block AS block
    JOIN fcon.version AS version ON version.tenant_id = block.tenant_id AND version.id = block.version_id
    JOIN fcon.partition AS part ON part.tenant_id = version.tenant_id AND part.id = version.partition_id
    JOIN fcon.catalog_entry AS dataset ON dataset.tenant_id = version.tenant_id AND dataset.id = version.dataset_id
    WHERE block.tenant_id = %(tenant_id)s AND version.tenant_id = %(tenant_id)s
        AND part.tenant_id = %(tenant_id)s AND dataset.tenant_id = %(tenant_id)s AND dataset.name = %(name)s AND dataset.kind = 'dataset'
        AND version.state = 'sealed' AND block.kind = 'records'
    ORDER BY version.id, block.number
"""


@dataclass(frozen=True)
class _SliceData:
    """A block's bytes, and the value of the table's field in its slice."""

    slice: str | None
    data: bytes


def sealed_by_slice(store, context, asked):
    """The records of the dataset's sealed versions, each a dict of its fields, by its slice's value of `field`."""
    name = "%s.%s" % (asked["package"], asked["dataset"])
    slices = {}
    with store.transaction(context) as tx:
        for row in tx.fetch_all(_SliceData, _SEALED_BLOCKS, {"name": name, "field": asked["field"]}):
            slices.setdefault(row.slice, []).extend(record.fields for record in decode_records(row.data))
    return {"slices": slices}


def _named_id(tx, name):
    """The id of the catalog entry named `name` in full, of any kind."""
    rows = tx.fetch_all(_Id, _NAMED, {"name": name})
    if len(rows) != 1:
        raise SystemExit("expected %s in the catalog, found %d" % (name, len(rows)))
    return rows[0].id


def _claim_and_end(tx, task_id, kind, outcome):
    """The task claimed, as a worker claims it, and ended: done, or failed with a lasting error.

    In the transaction that added it: a worker of the scenario that hosts the flow never sees it queued, so
    it can't claim it first.
    """
    claimed = claim(tx, default_settings(), kinds=[kind])
    if claimed is None or claimed.id != task_id:
        raise SystemExit("expected to claim the %s task %s, claimed %r" % (kind, task_id, claimed))
    if outcome == "done":
        finish(tx, claimed)
    else:
        fail(tx, claimed, LastingError(message=outcome))


def ended_read(store, context, asked):
    """A run of the flow, started, with a read task claimed and ended as `outcome` says: done, or failed saying it."""
    with store.transaction(context) as tx:
        flow_id = _named_id(tx, asked["flow"])
        run_id = add_run(tx, NewRun(flow_id=flow_id, started_by="backfill"))
        start_run(tx, run_id)
        task_id = add_task(tx, NewTask(kind="read", flow_id=flow_id, package_version=asked["version"], run_id=run_id))
        _claim_and_end(tx, task_id, "read", asked["outcome"])
    return {"run_id": str(run_id), "task_id": str(task_id)}


def _a_delivery(tx):
    """A delivery of its own for a deliver task to name: a package of a dataset and a route, a slice, a starting
    delivery (a task's delivery must exist)."""
    package = "work-%s" % new_id().hex[-12:]  # the random end: ids made together share their start
    version = tx.insert(PACKAGE_VERSION, {"package": package, "version": "1.0", "checksum": "0" * 64})["id"]
    dataset, route = (
        tx.insert(CATALOG_ENTRY, {"kind": kind, "name": "%s.%s" % (package, kind), "package": package,
                                  "package_version_id": version, "is_in_code": True})["id"]
        for kind in ("dataset", "route")
    )  # fmt: skip
    tx.insert(CATALOG_DEFINITION, {"package_version_id": version, "entry_id": dataset, "name": "%s.dataset" % package,
                                   "definition": Jsonb({"key": "id"})})  # fmt: skip
    partition = tx.insert(PARTITION, {"dataset_id": dataset, "values": Jsonb({}), "values_key": "{}"})["id"]
    return tx.insert(DELIVERY, {"route_id": route, "dataset_id": dataset, "partition_id": partition,
                                "commit_number": 1, "kind": "starting", "content": "state",
                                "state": "waiting"})["id"]  # fmt: skip


def failed_delivery(store, context, asked):
    """A deliver task of the flow, its delivery one of its own, claimed and failed saying `error`."""
    with store.transaction(context) as tx:
        flow_id = _named_id(tx, asked["flow"])
        task_id = add_task(tx, NewTask(kind="deliver", flow_id=flow_id, package_version=asked["version"],
                                       delivery_id=_a_delivery(tx)))  # fmt: skip
        _claim_and_end(tx, task_id, "deliver", asked["error"])
    return {"task_id": str(task_id)}


_DELIVER_LATER = """
    UPDATE fcon.task SET not_before = statement_timestamp() + %(delay)s
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s
"""


def waiting_delivery(store, context, asked):
    """One record read into the package's `dataset` and sealed: its delivery on `route`, waiting, its task not before
    `delay_s` seconds from now."""
    with store.transaction(context) as tx:
        dataset_id = _entry_id(tx, asked["package"], asked["dataset"], "dataset")
        route_id = _entry_id(tx, asked["package"], asked["route"], "route")
    read = start_read(store, context, Dataset(dataset_id, "id"))
    read.add([{"id": 1, "name": "first"}])
    read.seal()
    with store.transaction(context) as tx:
        [delivery] = tx.fetch_all(_Id, "SELECT id FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND route_id = %(id)s",
                                  {"id": route_id})  # fmt: skip
        tx.execute(_DELIVER_LATER, {"delivery_id": delivery.id, "delay": timedelta(seconds=asked["delay_s"])})
    return {"delivery_id": str(delivery.id)}


_OF_DELIVERY = "SELECT route_id, dataset_id FROM fcon.delivery WHERE tenant_id = %(tenant_id)s AND id = %(id)s"


@dataclass(frozen=True)
class _Ends:
    """The route and dataset of a delivery."""

    route_id: UUID
    dataset_id: UUID


def waiting_holds(store, context, asked):
    """`count` holds waiting, each of a delivery of its own held whole, made one after another: their ids, oldest
    first."""
    made = []
    with store.transaction(context) as tx:
        for _ in range(asked["count"]):
            delivery_id = _a_delivery(tx)
            ends = tx.fetch_one(_Ends, _OF_DELIVERY, {"id": delivery_id})
            made.append(tx.insert(HOLD, {"kind": "delivery", "route_id": ends.route_id, "dataset_id": ends.dataset_id,
                                         "delivery_id": delivery_id, "state": "waiting"})["id"])  # fmt: skip
    return {"holds": [str(each) for each in made]}


def operator_value(store, context, asked):
    """The operator's value of a setting of the entry named in full, written through the store's helper."""
    with store.transaction(context) as tx:
        entry_id = _named_id(tx, asked["name"])
        tx.insert(OPERATOR_SETTING, {"entry_id": entry_id, "setting": asked["setting"], "value": asked["value"]})
    return {"entry_id": str(entry_id)}


def stored(store, context, asked):
    """The records in the dataset's versions in `asked["state"]` (open unless it says), each a dict of its fields."""
    name = "%s.%s" % (asked["package"], asked["dataset"])
    with store.transaction(context) as tx:
        tx.execute("SET LOCAL lock_timeout = '20s'")  # a lock held elsewhere is reported, not waited on
        try:
            blocks = [row.data for row in tx.fetch_all(_Data, _BLOCKS_IN_STATE, {"name": name, "state": asked.get("state", "open")})]
        except Exception:
            print(_others(asked["database_url"]), file=sys.stderr)
            raise
    return {"records": [record.fields for data in blocks for record in decode_records(data)]}


def _others(database_url):
    """The database's other sessions, what they run and wait on: why a query waited on a lock."""
    import psycopg

    with psycopg.connect(database_url, autocommit=True) as connection:
        return connection.execute(
            "SELECT pid, state, wait_event_type, wait_event, left(query, 200) FROM pg_stat_activity"
            " WHERE datname = current_database() AND pid <> pg_backend_pid()"
        ).fetchall()


# -- run monitoring (basic-dashboard) ------------------------------------------------

MONITORING = "monitoring"  # the package the monitoring scenarios' flows, datasets and routes are entries of
MONITORING_VERSION = "1.0"


def _sql(asked, query, params=None):
    """A plain statement on the database, outside the store: times and states the engine stamps itself."""
    import psycopg

    with psycopg.connect(asked["database_url"], autocommit=True) as connection:
        connection.execute(query, params or {})


def clean_engine(store, context, asked):
    """The tenant's log lines, attempts, tasks, runs and workers removed: the scenario starts from none."""
    for table in ("task_log_line", "task_attempt", "task", "run", "worker"):
        _sql(asked, "DELETE FROM fcon.%s WHERE tenant_id = %%(tenant)s" % table, {"tenant": context.tenant_id})
    return {}


def _package_version(tx):
    """The monitoring package's version, added once."""
    found = tx.fetch_all(_Id, "SELECT id FROM fcon.package_version WHERE tenant_id = %(tenant_id)s"
                         " AND package = %(package)s AND version = %(version)s",
                         {"package": MONITORING, "version": MONITORING_VERSION})  # fmt: skip
    if found:
        return found[0].id
    return tx.insert(PACKAGE_VERSION, {"package": MONITORING, "version": MONITORING_VERSION, "checksum": "0" * 64})["id"]


def _entry(tx, kind, name):
    """The catalog entry of that kind named exactly `name`, added to the monitoring package once."""
    found = tx.fetch_all(_Id, _ENTRY, {"name": name, "kind": kind})
    if found:
        return found[0].id
    return tx.insert(CATALOG_ENTRY, {"kind": kind, "name": name, "package": MONITORING,
                                     "package_version_id": _package_version(tx), "is_in_code": True})["id"]  # fmt: skip


def _set_times(asked, run_id, state, created_ago, updated_ago):
    """The run's state, and its start and last move that many minutes ago."""
    _sql(asked, "UPDATE fcon.run SET state = %(state)s,"
                " created_at = statement_timestamp() - make_interval(mins => %(created)s),"
                " updated_at = statement_timestamp() - make_interval(mins => %(updated)s)"
                " WHERE id = %(id)s",
         {"state": state, "created": created_ago, "updated": updated_ago, "id": run_id})  # fmt: skip


def flow_run(store, context, asked):
    """A run of the flow named exactly `flow`, in `state`, started `started_minutes_ago` and last moved
    `ended_minutes_ago` minutes ago (by default as it started)."""
    with store.transaction(context) as tx:
        flow_id = _entry(tx, "flow", asked["flow"])
        run_id = add_run(tx, NewRun(flow_id=flow_id, started_by="backfill"))
        start_run(tx, run_id)
    started = asked.get("started_minutes_ago", 0)
    _set_times(asked, run_id, asked.get("state", "running"), started, asked.get("ended_minutes_ago", started))
    return {"run_id": str(run_id), "flow_id": str(flow_id)}


def run_state(store, context, asked):
    """The run moved to `state` now."""
    _sql(asked, "UPDATE fcon.run SET state = %(state)s, updated_at = statement_timestamp(),"
                " row_version = row_version + 1 WHERE id = %(id)s", {"state": asked["state"], "id": asked["run_id"]})
    return {}


def _a_route_delivery(tx, flow_id, route):
    """A delivery of a dataset of the flow's package to the route named exactly `route`."""
    dataset = _entry(tx, "dataset", "%s-records" % route)
    route_id = _entry(tx, "route", route)
    partition = tx.insert(PARTITION, {"dataset_id": dataset, "values": Jsonb({}), "values_key": ""})["id"]
    return tx.insert(DELIVERY, {"route_id": route_id, "dataset_id": dataset, "partition_id": partition,
                                "commit_number": 1, "kind": "starting", "content": "state",
                                "state": "waiting"})["id"]  # fmt: skip


def _log(store, context, claimed, attempt):
    """The attempt's lines logged as the host's `log` frames, through the product's own `PackageLog`."""
    lines = [tuple(line) for line in attempt.get("logs", [])]
    if "numbered" in attempt:
        lines += [("INFO", "line %05d" % number) for number in range(1, attempt["numbered"] + 1)]
    if not lines:
        return
    log = PackageLog(claimed, Redactor([attempt["secret"]] if "secret" in attempt else []),
                     TaskLogLines(store, context, claimed))  # fmt: skip
    for level, message in lines:
        log.log(Frame({"type": "log", "level": level, "logger": "%s.read" % MONITORING, "message": message}))
    log.flush()


def _ready_again(asked, task_id):
    """A retried task ready to be claimed at once, its wait over."""
    _sql(asked, "UPDATE fcon.task SET not_before = statement_timestamp() - interval '1 second' WHERE id = %(id)s", {"id": task_id})


def _attempt(store, context, task_id, kind, attempt):
    """One attempt of the task: claimed, its lines logged, and ended as `end` says (`claimed` leaves it claimed)."""
    with store.transaction(context) as tx:
        claimed = claim(tx, default_settings(), kinds=[kind])
    if claimed is None or claimed.id != task_id:
        raise SystemExit("expected to claim the %s task %s, claimed %r" % (kind, task_id, claimed))
    _log(store, context, claimed, attempt)
    end = attempt.get("end", "done")
    with store.transaction(context) as tx:
        if end == "done":
            finish(tx, claimed)
        elif end.startswith("retried: "):
            retry(tx, claimed, default_settings(), PassingError(message=end.removeprefix("retried: ")), lambda: 0.0)
        elif end.startswith("failed: "):
            fail(tx, claimed, LastingError(message=end.removeprefix("failed: ")))


def task(store, context, asked):
    """A task of the run, of `kind` (a deliver's to the route `route`), and its `attempts` played in order."""
    with store.transaction(context) as tx:
        run = tx.fetch_all(_Id, "SELECT flow_id AS id FROM fcon.run WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
                           {"id": asked["run_id"]})[0]  # fmt: skip
        delivery = _a_route_delivery(tx, run.id, asked["route"]) if asked["kind"] == "deliver" else None
        task_id = add_task(tx, NewTask(kind=asked["kind"], flow_id=run.id, package_version=MONITORING_VERSION,
                                       run_id=UUID(asked["run_id"]), delivery_id=delivery))  # fmt: skip
    for attempt in asked.get("attempts", []):
        _ready_again(asked, task_id)
        _attempt(store, context, task_id, asked["kind"], attempt)
    return {"task_id": str(task_id)}


def attempts(store, context, asked):
    """The `attempts` of the task `task_id`, of `kind`, played in order, as `task` plays them."""
    task_id = UUID(asked["task_id"])
    for attempt in asked["attempts"]:
        _ready_again(asked, task_id)
        _attempt(store, context, task_id, asked["kind"], attempt)
    return {}


_RECORD_BLOCK = """
    INSERT INTO fcon.record_block (tenant_id, id, created_at, created_by, version_id, number, kind, row_count, data)
    VALUES (%(tenant_id)s, %(id)s, statement_timestamp(), %(by)s, %(version_id)s, %(number)s, 'records',
        %(row_count)s, %(data)s)
"""


def records(store, context, asked):
    """The read's records, one per key, stored in an open version the read wrote, in blocks of `per_block`."""
    keys = asked["keys"]
    per_block = asked.get("per_block", 25)
    with store.transaction(context) as tx:
        dataset = _entry(tx, "dataset", asked["dataset"])
        version_id = _package_version(tx)
        tx.insert_if_absent(CATALOG_DEFINITION, {"package_version_id": version_id, "entry_id": dataset,
                                                 "name": asked["dataset"], "definition": Jsonb({"key": "id"})})  # fmt: skip
        partition = tx.insert(PARTITION, {"dataset_id": dataset, "values": Jsonb({}), "values_key": "{}"})["id"]
        version = tx.insert(VERSION, {"dataset_id": dataset, "partition_id": partition, "read_id": UUID(asked["task_id"]),
                                      "kind": "complete", "state": "open", "read_started_at": tx.now(),
                                      "package_version_id": version_id})["id"]  # fmt: skip
    for number, start in enumerate(range(0, len(keys), per_block)):  # bulk rows, as the read writes them
        block = [BlockRecord({"id": key, "secret_value": "value of %s" % key}) for key in keys[start:start + per_block]]
        _sql(asked, _RECORD_BLOCK, {"tenant_id": context.tenant_id, "by": context.actor, "id": new_id(),
                                    "version_id": version, "number": number, "row_count": len(block),
                                    "data": encode_records(block)})  # fmt: skip
    return {"version_id": str(version)}


def live_worker(store, context, asked):
    """A worker started and heard from now, running its hosts as `isolation` says (development when not given)."""
    hosted = (Hosted(MONITORING, MONITORING_VERSION),)
    worker_id = start_worker(store, context, "1.0", hosted, asked.get("isolation", "development"))
    beat(store, context, worker_id)
    return {"worker_id": str(worker_id)}


def stopped_worker(store, context, asked):
    """The worker `worker_id` marked stopped, as a clean stop does: no list or page counts it any more."""
    stop_worker(store, context, UUID(asked["worker_id"]))
    return {}


def waiting_reads(store, context, asked):
    """A run of the flow with `count` reads queued."""
    with store.transaction(context) as tx:
        flow_id = _entry(tx, "flow", asked["flow"])
        run_id = add_run(tx, NewRun(flow_id=flow_id, started_by="backfill"))
        start_run(tx, run_id)
        for _ in range(asked["count"]):
            add_task(tx, NewTask(kind="read", flow_id=flow_id, package_version=MONITORING_VERSION, run_id=run_id))
    return {"run_id": str(run_id)}


def other_tenant_run(store, context, asked):
    """A tenant of its own, `tenant`, and a run of its flow `flow`."""
    other = Context(tenant_id=asked["tenant"], actor=context.actor, request_id=context.request_id)
    with store.transaction(other) as tx:
        tx.insert_if_absent(TENANT, {"kind": "production"})
    return flow_run(store, other, asked)


def fill_registry(store, context, asked):
    """A stored file, complete, of as many bytes as the quota still allows: the registry is then full."""
    with store.transaction(context) as tx:
        limits, stored = lock_and_measure(tx)
        size = limits.quota_bytes - stored
        if size > 0:
            filler = hashlib.sha256(("a file filling the registry, %s" % uuid4()).encode()).hexdigest()
            tx.insert(STORED_FILE, {"sha256": filler, "size": size, "is_complete": True})
    return {"quota_bytes": limits.quota_bytes, "added_bytes": max(size, 0)}


def sweep_uploads(store, context, asked):
    """The sweeper's job removing uploads left incomplete for a day, run once."""
    remove_incomplete_uploads(store, context)
    return {}


WORK = {
    "queue-read": queue_read,
    "queue-run": queue_run,
    "past-start": past_start,
    "past-slice-start": past_slice_start,
    "sealed-by-slice": sealed_by_slice,
    "stored": stored,
    "ended-read": ended_read,
    "failed-delivery": failed_delivery,
    "waiting-delivery": waiting_delivery,
    "operator-value": operator_value,
    "waiting-holds": waiting_holds,
    "clean-engine": clean_engine,
    "flow-run": flow_run,
    "run-state": run_state,
    "task": task,
    "attempts": attempts,
    "records": records,
    "live-worker": live_worker,
    "stopped-worker": stopped_worker,
    "waiting-reads": waiting_reads,
    "other-tenant-run": other_tenant_run,
    "fill-registry": fill_registry,
    "sweep-uploads": sweep_uploads,
}


def main():
    """Does what argv[1] names with the JSON on standard input; prints the answer as JSON."""
    faulthandler.dump_traceback_later(60, exit=True)  # a hang is reported with where it was, not waited on
    asked = json.loads(sys.stdin.read())
    store = Store(OneConnectionEach(asked["database_url"], "fcon-acceptance"), SystemClock(), new_id)
    context = Context(tenant_id=DEFAULT_TENANT, actor="system:acceptance", request_id=str(uuid4()))
    print(json.dumps(WORK[sys.argv[1]](store, context, asked), default=str))


if __name__ == "__main__":
    main()
