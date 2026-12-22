"""Tests of `fcon data push` (events-and-readiness, design decision 10): the developer's stand-in for the receiver.

Each test has an upgraded database of its own, named by FCON_DATABASE_URL, with a dataset of full events and one of
trigger events in the catalog (recorded through the catalog's own code). The file is JSON lines, one event a line;
the command prints how many events it took and how many were repeats. Every refusal goes through the error helper,
exit code 2.
"""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import LiteralString

import psycopg
import pytest
from psycopg import sql

from fcon_cli.main import main
from fcon_server.catalog.definitions import read_definitions
from fcon_server.catalog.recording import record
from fcon_server.store.clock import SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.migrate import upgrade
from fcon_server.store.pool import OneConnectionEach
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role

pytestmark = pytest.mark.database

FULL = "shop-flows.order-events"
TRIGGER = "shop-flows.order-triggers"
READ = "shop-flows.orders"
BUCKETS = [{"name": "bucket", "kind": "bucket", "source": "", "buckets": 4}]


def a_dataset(name: str, event_kind: str | None) -> dict[str, object]:
    return {"name": name, "key": "order_id", "partition": BUCKETS, "time_zone": "UTC", "event_kind": event_kind}


@pytest.fixture
def database(empty_database_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[str]:
    """An upgraded database of the test's own with the datasets `FULL`, `TRIGGER` and `READ`, named by FCON_DATABASE_URL."""
    upgrade(empty_database_url, SystemClock())
    datasets = [a_dataset(FULL, "full"), a_dataset(TRIGGER, "trigger"), a_dataset(READ, None)]
    definitions = read_definitions({"package": "shop-flows", "version": "1.0", "datasets": datasets})
    store = Store(OneConnectionEach(empty_database_url, "test"), SystemClock(), new_id)
    record(
        store, Caller(Context(tenant_id="default", actor="system:test", request_id="test"), Role.DEVELOPER), definitions
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FCON_DATABASE_URL", empty_database_url)
    yield empty_database_url


def a_file(tmp_path: Path, *lines: str) -> str:
    """A JSON-lines file holding `lines`, one a line."""
    path = tmp_path / f"events-{len(list(tmp_path.iterdir()))}.jsonl"
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    return str(path)


def an_event(event_id: str, order_id: int = 1001, **more: object) -> str:
    return json.dumps({"id": event_id, "record": {"order_id": order_id, "status": "paid"}, **more})


def push(capsys: pytest.CaptureFixture[str], dataset: str, path: str) -> tuple[int, str, str]:
    """Runs `fcon data push`; gives its exit code, stdout and stderr."""
    code = main(["data", "push", dataset, path])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def refused(capsys: pytest.CaptureFixture[str], dataset: str, path: str) -> tuple[int, str]:
    """Runs `fcon data push`, which must be refused; gives its exit code and the first line it said on stderr."""
    code, _, err = push(capsys, dataset, path)
    return code, err.splitlines()[0]


def inbox(url: str, columns: LiteralString) -> list[tuple[object, ...]]:
    with psycopg.connect(url) as connection:
        query = sql.SQL("SELECT {} FROM fcon.inbox_event ORDER BY event_id").format(sql.SQL(columns))
        return connection.execute(query).fetchall()


# -- what it takes -----------------------------------------------------------------------------------


def test_pushing_events_says_how_many_were_taken(database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path):
    path = a_file(tmp_path, an_event("evt-1"), "", an_event("evt-2", 1002))

    assert push(capsys, FULL, path) == (0, "2 events taken, 0 repeated (already taken)\n", "")


def test_pushing_events_again_says_they_were_repeats(database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path):
    path = a_file(tmp_path, an_event("evt-1"))
    push(capsys, FULL, path)

    assert push(capsys, FULL, path) == (0, "0 events taken, 1 repeated (already taken)\n", "")


def test_one_event_taken_is_said_as_one(database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path):
    _, out, _ = push(capsys, FULL, a_file(tmp_path, an_event("evt-1")))

    assert out == "1 event taken, 0 repeated (already taken)\n"


def test_the_events_wait_in_the_inbox(database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path):
    push(capsys, FULL, a_file(tmp_path, an_event("evt-1"), an_event("evt-2", 1002)))

    assert inbox(database, "event_id, key, state") == [("evt-1", "1001", "waiting"), ("evt-2", "1002", "waiting")]


def test_an_events_numbers_stay_exact_in_the_inbox(database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path):
    line = '{"id": "evt-1", "record": {"order_id": 1001, "total": 12.10, "share": 0.30000000000000004}}'

    push(capsys, FULL, a_file(tmp_path, line))

    assert inbox(database, "payload::text") == [('{"share": 0.30000000000000004, "total": 12.10, "order_id": 1001}',)]


def test_a_trigger_event_names_its_key(database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path):
    push(capsys, TRIGGER, a_file(tmp_path, '{"id": "evt-1", "key": "1001"}', '{"id": "evt-2", "key": 1002}'))

    assert inbox(database, "kind, key") == [("trigger", "1001"), ("trigger", "1002")]


def test_an_events_optional_fields_are_kept(database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path):
    line = an_event(
        "evt-1", sequence=7, time="2026-10-18T09:30:00+02:00", source="shop", type="order.paid", deleted=True
    )

    push(capsys, FULL, a_file(tmp_path, line))

    [row] = inbox(database, "sequence, event_time = '2026-10-18T07:30:00Z', source, type, is_deleted")
    assert row == (7, True, "shop", "order.paid", True)


# -- what it refuses -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        ('{"key": "1001"}', "an event needs its id, a text"),
        ('{"id": 7, "key": "1001"}', "an event needs its id, a text"),
        ('{"id": "evt-1", "record": [1]}', "record is a JSON object"),
        ('{"id": "evt-1", "key": true}', "key is a text or a whole number"),
        ('{"id": "evt-1", "key": "1", "sequence": "7"}', "sequence is a whole number"),
        ('{"id": "evt-1", "key": "1", "sequence": true}', "sequence is a whole number"),
        ('{"id": "evt-1", "key": "1", "time": "yesterday"}', "time is a time with its offset"),
        ('{"id": "evt-1", "key": "1", "time": "2026-10-18T09:30:00"}', "time is a time with its offset"),
        ('{"id": "evt-1", "key": "1", "source": 1}', "source is a text"),
        ('{"id": "evt-1", "key": "1", "deleted": "yes"}', "deleted is true or false"),
        ('{"id": "evt-1", "key": "1", "colour": "red"}', "colour is not a field of an event"),
    ],
    ids=[
        "no-id",
        "id-not-text",
        "record-not-object",
        "key-not-text",
        "sequence-text",
        "sequence-bool",
        "time-not-time",
        "time-without-offset",
        "source-not-text",
        "deleted-not-bool",
        "unknown-field",
    ],
)
def test_a_line_that_is_not_an_event_is_refused_by_its_number(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path, line: str, reason: str
):
    path = a_file(tmp_path, '{"id": "evt-0", "key": "1"}', "", line)

    assert refused(capsys, TRIGGER, path) == (2, f"error: line 3 of {path} is not an event: {reason}.")


def test_an_event_the_inbox_refuses_is_refused_by_its_line(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    path = a_file(tmp_path, an_event("evt-1"), "", json.dumps({"id": "evt-2", "record": {"status": "paid"}}))

    assert refused(capsys, FULL, path) == (
        2,
        f"error: line 3 of {path} is not an event: a record has no order_id, the dataset's key.",
    )


def test_an_event_refused_keeps_none_of_the_file(database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path):
    push(capsys, FULL, a_file(tmp_path, an_event("evt-1"), json.dumps({"id": "", "record": {"order_id": 2}})))

    assert inbox(database, "event_id") == []


@pytest.mark.parametrize("line", ["[1, 2]", "{not json"], ids=["a-list", "not-json"])
def test_a_line_that_is_not_a_json_object_is_refused(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path, line: str
):
    path = a_file(tmp_path, an_event("evt-1"), line)

    assert refused(capsys, FULL, path) == (2, f"error: line 2 of {path} is not a JSON object.")


def test_a_file_that_cannot_be_read_is_refused(database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path):
    missing = str(tmp_path / "missing.jsonl")

    code, message = refused(capsys, FULL, missing)

    assert (code, message.startswith(f"error: cannot read {missing}: ")) == (2, True)


def test_a_dataset_the_catalog_does_not_have_is_refused(
    database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    assert refused(capsys, "shop-flows.returns", a_file(tmp_path, an_event("evt-1"))) == (
        2,
        "error: the catalog has no dataset shop-flows.returns.",
    )


def test_a_dataset_not_fed_by_events_is_refused(database: str, capsys: pytest.CaptureFixture[str], tmp_path: Path):
    assert refused(capsys, READ, a_file(tmp_path, an_event("evt-1"))) == (
        2,
        f"error: the dataset {READ} is not fed by events, so it takes none.",
    )
