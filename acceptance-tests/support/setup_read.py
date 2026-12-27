"""Test support run with the workspace's Python, never imported by the suite: a read of a JSON-lines file
into a dataset, done as the developer's `fcon data read` does it, for a scenario's setup.

    uv run --project <repo> python acceptance-tests/support/setup_read.py <dataset> <file> --key K [--by S]
        [--time-zone Z] [--complete --slice V ...] [--allow-empty] [--leave-killed]

The product refuses `fcon data read` for a dataset a flow reads (newest-version-wins, design decision 6):
"run the flow instead". The deliveries, events-and-readiness, route-transforms and ledger scenarios still
put their orders into such datasets as setup, so this helper reads them in through the same functions the
command calls (`start_read`, `Read.add`, `Read.delete_missing`, `Read.seal`), as `system:acceptance`, without the command's check.
A test way in, never a flag of the product (the owner, 26-Dec-2026).

It takes the command's arguments and prints what the command prints: one line per slice sealed (the
command's own `sealed_line`), or a problem as the error helper words it, with its exit code. So the page
object reads its answer as it reads the command's (pages/data_commands.py).

`--leave-killed` leaves the read as a killed command leaves it: its records stored in its open versions,
never sealed, and its lease run out more than five minutes ago (running-work, a killed read).
"""

import argparse
import faulthandler
import os
import sys
from datetime import timedelta
from pathlib import Path
from dataclasses import dataclass
from uuid import UUID, uuid4

import psycopg

from fcon_cli import problems
from fcon_cli.data import BY_LABEL, KEY_LABEL, TIME_ZONE_LABEL, read_records, sealed_line
from fcon_cli.problems import ProblemError
from fcon_sdk.core.keys import record_key
from fcon_sdk.core.partitions import slice_values
from fcon_server.data.partitions import ensure_partition, parse_scheme, parse_slice
from fcon_server.data.reading import start_read
from fcon_server.data.versions import Dataset, EmptySliceError, ReadInProgressError
from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.transaction import Store
from fcon_server.users.tenant import DEFAULT_TENANT

PROBLEM_EXIT = 2  # the error helper's exit code, as the command's
KILLED_AGO = timedelta(minutes=10)  # a killed read's start; its lease ran out six minutes ago
LEASE_RAN_OUT_AGO = timedelta(minutes=6)



@dataclass(frozen=True)
class _Id:
    """A catalog entry's id."""

    id: UUID


_DATASET = "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND kind = 'dataset' AND name = %(name)s"

# A killed command's read: its open versions' lease run out, its start further back. Plain SQL: the times are the
# database's, as the product judges leases by them.
_KILLED = """
    UPDATE fcon.version SET lease_expires_at = statement_timestamp() - %(lease)s,
        read_started_at = statement_timestamp() - %(started)s
    WHERE tenant_id = %(tenant_id)s AND read_id = %(read_id)s AND state = 'open'
"""


def _arguments(argv):
    """The command's arguments, as `fcon data read` takes them, and `--leave-killed`."""
    parser = argparse.ArgumentParser(prog="setup_read.py")
    parser.add_argument("dataset")
    parser.add_argument("file", type=Path)
    parser.add_argument("--key", required=True)
    parser.add_argument("--by", default="")
    parser.add_argument("--time-zone", default="UTC")
    parser.add_argument("--complete", action="store_true")
    parser.add_argument("--slice", action="append", default=[])
    parser.add_argument("--allow-empty", action="store_true")
    parser.add_argument("--leave-killed", action="store_true")
    return parser.parse_args(argv)


def _dataset_id(store, context, name):
    """The catalog's dataset of that full name; a problem when there is none."""
    with store.transaction(context) as tx:
        found = tx.fetch_one(_Id, _DATASET, {"name": name})
    if found is None:
        raise ProblemError(problems.no_such_dataset(name))
    return found.id


def _keep_scheme(store, context, dataset, asked, slices):
    """The read's key and scheme kept in the labels of every slice it reads, as the command keeps them."""
    labels = {KEY_LABEL: asked.key, BY_LABEL: asked.by, TIME_ZONE_LABEL: asked.time_zone}
    with store.transaction(context) as tx:
        for values in {repr(sorted(values.items())): values for values in slices}.values():
            ensure_partition(tx, dataset.id, dataset.scheme, values, labels)


def _leave_killed(database_url, context, read):
    """The read left open, as a killed command leaves it, its lease run out long ago."""
    with psycopg.connect(database_url, autocommit=True) as connection:
        connection.execute(_KILLED, {"lease": LEASE_RAN_OUT_AGO, "started": KILLED_AGO,
                                     "tenant_id": context.tenant_id, "read_id": read.read_id})  # fmt: skip
    print("read %s left open, its lease run out %d minutes ago" % (read.read_id, LEASE_RAN_OUT_AGO.total_seconds() // 60))


def read(database_url, asked):
    """Reads the file into the dataset as `fcon data read` does, printing what the command prints."""
    store = Store(OneConnectionEach(database_url, "fcon-acceptance"), SystemClock(), new_id)
    context = Context(tenant_id=DEFAULT_TENANT, actor="system:acceptance", request_id=str(uuid4()))
    scheme = parse_scheme(asked.by, asked.time_zone)
    complete = [parse_slice(scheme, text) for text in asked.slice] if asked.complete else None
    records = [record for _, record in read_records(asked.file)]
    dataset = Dataset(_dataset_id(store, context, asked.dataset), asked.key, scheme, None, asked.allow_empty)
    values = [slice_values(scheme, record, record_key(record, asked.key)) for record in records]
    _keep_scheme(store, context, dataset, asked, [*values, *(complete or [])])
    started = start_read(store, context, dataset, complete)
    started.add(records)
    if asked.leave_killed:
        _leave_killed(database_url, context, started)
        return
    try:
        if complete is not None:  # the file is the whole source: what it lacks is not there, as the command says
            started.delete_missing()
        results = started.seal()
    except EmptySliceError as err:
        started.clean_up()
        raise ProblemError(problems.slice_would_be_emptied(err.slice_name, held_elsewhere=err.held_elsewhere)) from None
    for result in results:
        print(sealed_line(result))


def main():
    """Reads as asked on the command line; a problem is printed as the error helper words it."""
    faulthandler.dump_traceback_later(120, exit=True)  # a hang is reported with where it was, not waited on
    try:
        read(os.environ["FCON_DATABASE_URL"], _arguments(sys.argv[1:]))
    except ReadInProgressError as err:
        print(problems.slice_read_already(err.slice_name, err.version_id).text(), file=sys.stderr)
        return PROBLEM_EXIT
    except ProblemError as err:
        print(err.problem.text(), file=sys.stderr)
        return PROBLEM_EXIT
    return 0


if __name__ == "__main__":
    sys.exit(main())
