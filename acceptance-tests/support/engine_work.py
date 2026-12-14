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
(`add_run`, `add_task`): the worker takes it from there. `past-start` adds a start of a flow
on its schedule, hours before the top of this hour, recorded skipped as an earlier leader would
have written it (`add_run`): the scheduler's timetable resumes after it. `stored` gives the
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
delivery must exist, #36); `operator-value` gives a catalog entry an operator's value of a
connector's setting through the store's helper, with its audit record, as no
command takes a connector's setting yet.
"""

import faulthandler
import json
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from fcon_server.data.blocks import decode_records
from fcon_server.data.partitions import ensure_partition, parse_scheme
from fcon_server.engine.attempts import LastingError, fail, finish
from fcon_server.engine.claims import claim
from fcon_server.engine.runs import NewRun, add_run, start_run
from fcon_server.engine.settings import default_settings
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.tables import CATALOG_ENTRY, DELIVERY, OPERATOR_SETTING, PACKAGE_VERSION, PARTITION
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
    """A run of the flow, started by hand and queued, with its plan task on the version."""
    with store.transaction(context) as tx:
        flow_id = _entry_id(tx, asked["package"], asked["flow"], "flow")
        run_id = add_run(tx, NewRun(flow_id=flow_id, started_by="hand", start_key=str(uuid4())))
        task_id = add_task(tx, NewTask(kind="plan", flow_id=flow_id, package_version=asked["version"], run_id=run_id))
    return {"run_id": str(run_id), "task_id": str(task_id)}


def past_start(store, context, asked):
    """A start of the flow on its schedule at the top of the hour `hours_ago` hours back, recorded skipped saying
    `reason`, as an earlier leader would have written it."""
    hour = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    scheduled_at = hour - timedelta(hours=asked["hours_ago"])
    with store.transaction(context) as tx:
        flow_id = _entry_id(tx, asked["package"], asked["flow"], "flow")
        run_id = add_run(tx, NewRun(flow_id=flow_id, started_by="schedule", scheduled_at=scheduled_at,
                                    skip_reason=asked["reason"]))  # fmt: skip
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


def _claim_and_end(store, context, task_id, kind, outcome):
    """The task claimed, as a worker claims it, and ended: done, or failed with a lasting error."""
    with store.transaction(context) as tx:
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
    _claim_and_end(store, context, task_id, "read", asked["outcome"])
    return {"run_id": str(run_id), "task_id": str(task_id)}


def _a_delivery(tx):
    """A delivery of its own for a deliver task to name: a package of a dataset and a route, a slice, a starting
    delivery (a task's delivery must exist)."""
    package = "work-%s" % new_id().hex[:8]
    version = tx.insert(PACKAGE_VERSION, {"package": package, "version": "1.0", "checksum": "0" * 64})["id"]
    dataset, route = (
        tx.insert(CATALOG_ENTRY, {"kind": kind, "name": "%s.%s" % (package, kind), "package": package,
                                  "package_version_id": version, "is_in_code": True})["id"]
        for kind in ("dataset", "route")
    )  # fmt: skip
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
    _claim_and_end(store, context, task_id, "deliver", asked["error"])
    return {"task_id": str(task_id)}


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


WORK = {
    "queue-read": queue_read,
    "queue-run": queue_run,
    "past-start": past_start,
    "past-slice-start": past_slice_start,
    "sealed-by-slice": sealed_by_slice,
    "stored": stored,
    "ended-read": ended_read,
    "failed-delivery": failed_delivery,
    "operator-value": operator_value,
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
