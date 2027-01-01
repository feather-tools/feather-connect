"""Prove that the starting schema makes the database the migrations it replaced made (issue #266; ADR 0068).

    uv run scripts/compare_schemas.py            # against the 42 migrations, as they were at REPLACED_AT
    uv run scripts/compare_schemas.py <commit>   # against the migrations of another commit

It makes two throwaway databases on the server FCON_DATABASE_URL names (from the environment, else from
.env), both dropped at the end: one upgraded by the commit's migrations, read from git, one by the starting
schema alone. Then it lists each database, a line per thing: tables and how they are split and stored,
columns, constraints, indexes, triggers, functions, sequences, and the rows the upgrade writes. The order of a
table's columns isn't compared.

`ON_PURPOSE` names what was changed on purpose: what the starting schema makes of it, and why. Exit 1 with a
line per other difference, and per name there that is no longer as it says; else 0. CI runs it in the checks
job.
"""

import argparse
import os
import sys
import tempfile
import uuid
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from psycopg import conninfo, sql

from check_migrations import REPLACED_AT, GitError, base_files
from fcon_cli.settings import ENV_FILE, read_env_file
from fcon_server.store.clock import FixedClock
from fcon_server.store.migrate import MIGRATIONS, STARTING_SCHEMA, upgrade

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2027, 1, 1, tzinfo=UTC)  # both upgrades run at one time, so their rows' times are the same

_INTERVAL = "nothing set a task's interval_at"
_PREDECESSOR = "nothing set a task's waits_for_task_id: a run queued behind another finds it by its flow"
_LOCATION = "a block's location had one value; object storage (M2, R3.16) adds what it needs (the owner, 01-Jan-2027)"
_DEVELOPER = "the developer role is retired (ADR 0052)"

# What differs from the replaced migrations on purpose, as `listing` names it: what the starting schema makes
# of it (None: nothing), and why.
ON_PURPOSE: dict[str, tuple[str | None, str]] = {
    "column task.interval_at": (None, _INTERVAL),
    "index task_poll": (None, _INTERVAL),
    "constraint task.task_references": (
        (
            "CHECK ( CASE kind"
            " WHEN 'plan'::text THEN ((run_id IS NOT NULL) AND (partition_id IS NULL) AND (delivery_id IS NULL))"
            " WHEN 'read'::text THEN ((run_id IS NOT NULL) AND (delivery_id IS NULL))"
            " WHEN 'seal'::text THEN ((run_id IS NOT NULL) AND (partition_id IS NOT NULL) AND (delivery_id IS NULL))"
            " ELSE (delivery_id IS NOT NULL) END)"
        ),
        _INTERVAL,
    ),
    "column task.waits_for_task_id": (None, _PREDECESSOR),
    "constraint task.task_waits_for": (None, _PREDECESSOR),
    "index task_waits_for_task_id": (None, _PREDECESSOR),
    "index task_waiting_for_predecessor": (
        (
            "CREATE INDEX task_waiting_for_predecessor ON fcon.task USING btree (tenant_id, run_id)"
            " WHERE ((state = 'waiting'::text) AND (waiting_reason = 'predecessor'::text))"
        ),
        _PREDECESSOR,
    ),
    "column record_block.location": (None, _LOCATION),
    "constraint record_block.record_block_location": (None, _LOCATION),
    "constraint record_block.record_block_data_here": (None, _LOCATION),
    "column record_block.data": ("bytea NOT NULL STORAGE x", _LOCATION),
    "column snapshot_block.location": (None, _LOCATION),
    "constraint snapshot_block.snapshot_block_location": (None, _LOCATION),
    "constraint snapshot_block.snapshot_block_data_here": (None, _LOCATION),
    "column snapshot_block.data": ("bytea NOT NULL STORAGE x", _LOCATION),
    "constraint user.user_role": (
        "CHECK ((role = ANY (ARRAY['viewer'::text, 'operator'::text, 'administrator'::text])))",
        _DEVELOPER,
    ),
    "constraint api_token.api_token_role": (
        "CHECK ((role = ANY (ARRAY['viewer'::text, 'operator'::text])))",
        _DEVELOPER,
    ),
    "column api_token.user_id": ("uuid NOT NULL STORAGE p", "no token is left from before tokens had users"),
    "column worker.isolation": ("text NOT NULL STORAGE x", "no worker is left from before its row said this"),
    "constraint task.task_of_delivery": (
        "FOREIGN KEY (tenant_id, delivery_id) REFERENCES fcon.delivery(tenant_id, id)",
        "no deliver task is left from before deliveries were kept, so the reference is checked for every row",
    ),
    "index run_flow_id": (None, "run_flow_created_at starts with the same columns"),
}

# Each query gives (name, description) rows. The partitions of a table split by day or month are left
# out: the upgrade makes them, not the migrations. Postgres's own functions spell each definition, so two
# ways of writing one thing read the same.
_QUERIES = (
    """
    SELECT 'table ' || relname, concat_ws(' ', relkind::text, pg_get_partkeydef(oid), reloptions::text)
    FROM pg_class
    WHERE relnamespace = 'fcon'::regnamespace AND relkind IN ('r', 'p', 'v', 'm') AND NOT relispartition
    """,
    """
    SELECT 'column ' || relname || '.' || attname, concat_ws(' ',
        format_type(atttypid, atttypmod),
        CASE WHEN attcollation <> typcollation THEN 'COLLATE ' || attcollation::regcollation END,
        CASE WHEN attnotnull THEN 'NOT NULL' END,
        'DEFAULT ' || pg_get_expr(adbin, adrelid),
        'STORAGE ' || attstorage::text, 
        nullif(attidentity::text, ''), nullif(attgenerated::text, ''))
    FROM pg_attribute
    JOIN pg_class ON pg_class.oid = attrelid
    JOIN pg_type ON pg_type.oid = atttypid
    LEFT JOIN pg_attrdef ON adrelid = attrelid AND adnum = attnum
    WHERE relnamespace = 'fcon'::regnamespace AND relkind IN ('r', 'p') AND NOT relispartition
        AND attnum > 0 AND NOT attisdropped
    """,
    # A NOT NULL is the column's own (its constraint's name follows the table's history).
    """
    SELECT 'constraint ' || relname || '.' || conname, pg_get_constraintdef(pg_constraint.oid)
    FROM pg_constraint
    JOIN pg_class ON pg_class.oid = conrelid
    WHERE relnamespace = 'fcon'::regnamespace AND NOT relispartition AND contype <> 'n'
    """,
    """
    SELECT 'index ' || index.relname, pg_get_indexdef(index.oid)
    FROM pg_index
    JOIN pg_class AS index ON index.oid = indexrelid
    JOIN pg_class AS of_table ON of_table.oid = indrelid
    WHERE of_table.relnamespace = 'fcon'::regnamespace AND NOT of_table.relispartition
    """,
    """
    SELECT 'trigger ' || relname || '.' || tgname, pg_get_triggerdef(pg_trigger.oid) || ' ' || tgenabled::text
    FROM pg_trigger
    JOIN pg_class ON pg_class.oid = tgrelid
    WHERE relnamespace = 'fcon'::regnamespace AND NOT relispartition AND NOT tgisinternal
    """,
    """
    SELECT 'function ' || oid::regprocedure, pg_get_functiondef(oid)
    FROM pg_proc
    WHERE pronamespace = 'fcon'::regnamespace
    """,
    """
    SELECT 'sequence ' || sequencename,
        concat_ws(' ', data_type, start_value, min_value, max_value, increment_by, cycle, cache_size)
    FROM pg_sequences
    WHERE schemaname = 'fcon'
    """,
)
_RECORDED = "table migration"  # which files ran: it differs, by design


def listing(url: str) -> dict[str, str]:
    """Everything the database at `url` has in the schema `fcon`, by name, each described in one text."""
    with psycopg.connect(url) as connection:
        found = {
            str(name): " ".join(str(text).split())
            for query in _QUERIES
            for name, text in connection.execute(query.encode())
        }
        for table in [name for name in found if name.startswith("table ") and name != _RECORDED]:
            rows = sql.SQL("SELECT to_jsonb(row)::text FROM {} AS row ORDER BY 1").format(
                sql.Identifier("fcon", table.removeprefix("table "))
            )
            if written := [str(row) for (row,) in connection.execute(rows)]:
                found[f"rows of {table.removeprefix('table ')}"] = "\n".join(written)
    return found


def differences(
    before: Mapping[str, str], after: Mapping[str, str], on_purpose: Mapping[str, tuple[str | None, str]]
) -> list[str]:
    """A line for each thing the second listing has otherwise than expected.

    Expected is what the first listing has, or, for a name `on_purpose`, what it says there. A name there
    that doesn't differ between the two is a line too.
    """
    lines: list[str] = []
    for name in sorted(before.keys() | after.keys() | on_purpose.keys()):
        was, now = before.get(name), after.get(name)
        expected = on_purpose[name][0] if name in on_purpose else was
        if name in on_purpose and was == now:
            lines.append(f"{name} is in ON_PURPOSE, but it doesn't differ. Take it out.")
        elif now != expected:
            lines.append(
                f"{name} differs.\n  expected: {expected or 'nothing'}\n  the starting schema makes: {now or 'nothing'}"
            )
    return lines


@contextmanager
def throwaway_database(server_url: str) -> Generator[str]:
    """Creates a new, empty database on the server, gives its address, and drops it afterwards."""
    name = f"feather_compare_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(server_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            yield conninfo.make_conninfo(server_url, dbname=name)
        finally:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def listing_of(files: Mapping[str, bytes], server_url: str) -> dict[str, str]:
    """What the migrations `files` make of an empty database, which is dropped afterwards."""
    with tempfile.TemporaryDirectory() as folder, throwaway_database(server_url) as url:
        for name, text in files.items():
            (Path(folder) / name).write_bytes(text)
        upgrade(url, FixedClock(NOW), directory=Path(folder))
        return listing(url)


def _server_url() -> str | None:
    """The database server's address, from the environment, else from .env; None when neither has it."""
    return {**read_env_file(ROOT / ENV_FILE), **os.environ}.get("FCON_DATABASE_URL")


def main(
    argv: Sequence[str],
    root: Path = ROOT,
    on_purpose: Mapping[str, tuple[str | None, str]] = ON_PURPOSE,
    server_url: Callable[[], str | None] = _server_url,
) -> int:
    """Compares the starting schema with the migrations of the commit the arguments name; 1 when they differ, else 0."""
    parser = argparse.ArgumentParser(prog="compare_schemas.py", description="Compare the starting schema.")
    parser.add_argument("commit", nargs="?", default=REPLACED_AT, help="the commit whose migrations it replaced")
    commit = parser.parse_args(argv).commit
    url = server_url()
    if url is None:
        print("error: FCON_DATABASE_URL is not set (environment or .env).", file=sys.stderr)
        return 1
    try:
        replaced = base_files(root, commit)
    except GitError:
        print(f"error: cannot read {commit} from git. Fetch it first: git fetch origin main", file=sys.stderr)
        return 1
    before = listing_of(replaced, url)
    after = listing_of({STARTING_SCHEMA: (MIGRATIONS / STARTING_SCHEMA).read_bytes()}, url)
    found = differences(before, after, on_purpose)
    for line in found:
        print(f"error: {line}", file=sys.stderr)
    if found:
        return 1
    print(f"the same: {len(after)} things compared, {len(on_purpose)} changed on purpose.")
    return 0


if __name__ == "__main__":  # pragma: no cover - the command CI runs; main() is tested
    sys.exit(main(sys.argv[1:]))
