"""A complete read's checks of the records its list lacked, in its read task (newest-version-wins, design decision 7).

Each test records a package of its own whose source reads a file beside its code (`held.json`):
its list leaves out a record marked unlisted, and, for a source that fetches, a fetch gives each
record the file holds, or says it is gone. The dataset holds records 1 and 2 before the read;
the read task runs in a real host; the tests look at what the read stored and how the task ended.
The fault tests (`test_faults_checks`) cover the checks across tries, budgets and crashes.
"""

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import cast
from uuid import UUID

import pytest

from fcon_server.connections.tokens import WaitForSignIn
from fcon_server.data.blocks import decode_fingerprints
from fcon_server.data.partitions import ensure_partition, parse_scheme
from fcon_server.data.reading import start_read
from fcon_server.data.versions import Dataset
from fcon_server.engine.claims import ClaimedTask, claim
from fcon_server.engine.runs import NewRun, add_run, start_run
from fcon_server.engine.settings import default_settings
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.hosting import session
from fcon_server.store.context import Context
from fcon_server.store.errors import StoreError
from fcon_server.store.tables import OPERATOR_SETTING
from fcon_server.store.transaction import Store
from fcon_server.worker import checks
from fcon_server.worker.hosts import Host, HostedCode, start_host
from fcon_server.worker.reads import RunningTask, run_read

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

DATASETS = """
import json
import os
import pathlib

import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination

HELD = pathlib.Path(__file__).parent / "held.json"


def _held():
    return json.loads(HELD.read_text(encoding="utf-8"))


class Listing(fc.Source):
    # Lists every record the file holds but those marked unlisted.

    def read(self, ctx, pos, partition=None):
        yield fc.Block([{"id": each["id"]} for each in _held().values() if not each.get("unlisted")], last=True)


class Fetching(Listing):
    # And fetches a record by its key: gone when the file holds none; nothing said of one marked silent;
    # one marked busy fails for now; one marked dies ends the host's process. Each key asked is noted in asked.json.

    def fetch(self, ctx, keys):
        asked = HELD.with_name("asked.json")
        asked.write_text(json.dumps([*(json.loads(asked.read_text()) if asked.exists() else []), *keys]))
        held = _held()
        if any(held.get(key, {}).get("dies") for key in keys):
            os._exit(1)
        if any(held.get(key, {}).get("busy") for key in keys):
            raise fc.Retry(reason="the shop is busy")
        found = [{"id": held[key]["id"]} for key in keys if key in held and not held[key].get("silent")]
        yield fc.Block(found, deletes=[fc.Deleted(key) for key in keys if key not in held], last=True)


listed = fc.Dataset("listed", source=Listing(), key="id", change=fc.Full())
listed_flow = fc.Flow("listed-copy", listed, to=[MemoryDestination("listed-out")])
fetched = fc.Dataset("fetched", source=Fetching(), key="id", change=fc.Full())
fetched_flow = fc.Flow("fetched-copy", fetched, to=[MemoryDestination("fetched-out")])
"""


@dataclass(frozen=True)
class Id:
    id: UUID


@dataclass(frozen=True)
class Text:
    text: str


@dataclass(frozen=True)
class Data:
    data: bytes


_ENTRY = "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %(tenant_id)s AND name = %(name)s"
_LINES = "SELECT message AS text FROM fcon.task_log_line WHERE tenant_id = %(tenant_id)s AND task_id = %(id)s"
_STATE = "SELECT state AS text FROM fcon.task WHERE tenant_id = %(tenant_id)s AND id = %(id)s"
_READY = "UPDATE fcon.task SET not_before = statement_timestamp() WHERE tenant_id = %(tenant_id)s AND id = %(id)s"
_LIST_ENDED = """
    SELECT count(*)::text AS text FROM fcon.version
    WHERE tenant_id = %(tenant_id)s AND read_id = %(id)s AND state = 'open' AND list_asked IS NOT NULL
"""
_OPEN_RECORDS = """
    SELECT block.data FROM fcon.record_block AS block
    JOIN fcon.version AS version ON version.tenant_id = block.tenant_id AND version.id = block.version_id
    WHERE block.tenant_id = %(tenant_id)s AND version.tenant_id = %(tenant_id)s AND version.read_id = %(id)s
        AND version.state = 'open' AND block.kind = 'records'
"""


@pytest.fixture
def recorded(record_package: Callable[[str], HostedCode]) -> HostedCode:
    """The package, recorded at version 1.0, its file holding records 1 and 2."""
    code = record_package(DATASETS)
    holds(code, {"1": {"id": 1}, "2": {"id": 2}})
    return code


@pytest.fixture
def host(recorded: HostedCode) -> Iterator[Host]:
    """A host of the recorded package's code, stopped after the test."""
    started = start_host(recorded)
    yield started
    started.close()


def holds(code: HostedCode, records: dict[str, dict[str, object]]) -> None:
    """The source's file holds these records, by key, from now on."""
    (Path(code.source) / code.module / "held.json").write_text(json.dumps(records), encoding="utf-8")


def held_before(
    store: Store, tenant: Context, code: HostedCode, dataset: str, keys: tuple[int | str, ...] = (1, 2)
) -> None:
    """The dataset holds these records, 1 and 2 unless told, sealed by a read of its own."""
    with store.transaction(tenant) as tx:
        found = tx.fetch_one(Id, _ENTRY, {"name": f"{code.hosted.package}.{dataset}"})
    assert found is not None
    read = start_read(store, tenant, Dataset(found.id, "id", parse_scheme("")), [{}])
    read.add([{"id": key} for key in keys])
    read.seal()


def claimed_read(store: Store, tenant: Context, code: HostedCode, dataset: str) -> ClaimedTask:
    """A run of the dataset's flow with a read of the whole dataset, claimed."""
    with store.transaction(tenant) as tx:
        flow = tx.fetch_one(Id, _ENTRY, {"name": f"{code.hosted.package}.{dataset}-copy"})
        entry = tx.fetch_one(Id, _ENTRY, {"name": f"{code.hosted.package}.{dataset}"})
        assert flow is not None and entry is not None
        partition = ensure_partition(tx, entry.id, parse_scheme(""), {})
        run_id = add_run(tx, NewRun(flow_id=flow.id, started_by="backfill"))
        assert run_id is not None
        start_run(tx, run_id)
        add_task(tx, NewTask("read", flow.id, "1.0", run_id=run_id, partition_id=partition.id))
        claimed = claim(tx, default_settings(), kinds=["read"])
    assert claimed is not None
    return claimed


def read_once(store: Store, tenant: Context, code: HostedCode, host: Host, dataset: str) -> ClaimedTask:
    """The dataset held as records 1 and 2, then a read task of it run once."""
    held_before(store, tenant, code, dataset)
    claimed = claimed_read(store, tenant, code, dataset)
    run_read(store, tenant, RunningTask(claimed, default_settings()), host, code)
    return claimed


def lines(store: Store, tenant: Context, claimed: ClaimedTask) -> list[str]:
    """What the task logged."""
    with store.transaction(tenant) as tx:
        return [each.text for each in tx.fetch_all(Text, _LINES, {"id": claimed.id})]


def state(store: Store, tenant: Context, claimed: ClaimedTask) -> str | None:
    """The task's state."""
    with store.transaction(tenant) as tx:
        found = tx.fetch_one(Text, _STATE, {"id": claimed.id})
    return None if found is None else found.text


def deleted(store: Store, tenant: Context, claimed: ClaimedTask) -> list[str]:
    """The keys the read stored deletes of, not yet sealed."""
    with store.transaction(tenant) as tx:
        blocks = tx.fetch_all(Data, _OPEN_RECORDS, {"id": claimed.id})
    return sorted(str(key) for each in blocks for key, print_ in decode_fingerprints(each.data, "id") if print_ is None)


def test_a_record_a_list_lacked_that_the_source_cannot_fetch_is_counted_and_kept(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    holds(recorded, {"1": {"id": 1}})

    claimed = read_once(store, tenant, recorded, host, "listed")

    assert (deleted(store, tenant, claimed), [each for each in lines(store, tenant, claimed) if "missing" in each]) == (
        [],
        ["1 record was missing from the list and not deleted, as the source can't fetch a record by its key: kept"],
    )


def test_a_record_a_list_lacked_that_the_source_says_is_gone_is_stored_as_a_delete(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    holds(recorded, {"1": {"id": 1}})

    claimed = read_once(store, tenant, recorded, host, "fetched")

    assert (state(store, tenant, claimed), deleted(store, tenant, claimed)) == ("done", ["2"])


def test_a_record_a_list_lacked_that_the_source_still_has_is_not_deleted(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    holds(recorded, {"1": {"id": 1}, "2": {"id": 2, "unlisted": True}})

    claimed = read_once(store, tenant, recorded, host, "fetched")

    assert (state(store, tenant, claimed), deleted(store, tenant, claimed)) == ("done", [])


def test_an_empty_list_checks_nothing_leaving_the_seal_to_refuse_it(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    holds(recorded, {})

    claimed = read_once(store, tenant, recorded, host, "fetched")

    assert (state(store, tenant, claimed), deleted(store, tenant, claimed)) == ("done", [])


def test_a_complete_read_that_lacked_nothing_logs_nothing_of_it(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    claimed = read_once(store, tenant, recorded, host, "listed")

    assert [each for each in lines(store, tenant, claimed) if "missing" in each] == []


def test_long_keys_a_list_lacked_are_asked_for_in_requests_whose_header_fits(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    """600 keys of 150 characters: 500 of them would spell a header past the protocol's cap."""
    gone = tuple(f"{number:0150d}" for number in range(600))
    held_before(store, tenant, recorded, "fetched", (1, *gone))
    holds(recorded, {"1": {"id": 1}})
    claimed = claimed_read(store, tenant, recorded, "fetched")

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    assert (state(store, tenant, claimed), len(deleted(store, tenant, claimed))) == ("done", len(gone))


def test_long_keys_all_gone_are_asked_for_in_requests_whose_answer_fits_too(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    """Review 2, level 2.4: 32 keys of 170 characters outside ASCII fit a request, but an answer names each twice."""
    gone = tuple("\u4e00" * 169 + chr(0x4E00 + number) for number in range(1, 33))
    held_before(store, tenant, recorded, "fetched", (1, *gone))
    holds(recorded, {"1": {"id": 1}})
    claimed = claimed_read(store, tenant, recorded, "fetched")

    run_read(store, tenant, RunningTask(claimed, default_settings()), host, recorded)

    assert (state(store, tenant, claimed), len(deleted(store, tenant, claimed))) == ("done", len(gone))


def asked(code: HostedCode) -> list[str]:
    """The keys the source was asked to fetch, in order."""
    path = Path(code.source) / code.module / "asked.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def test_the_next_try_asks_again_only_what_has_no_answer(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    held_before(store, tenant, recorded, "fetched", (1, 2, 3))
    unlisted: dict[str, object] = {"unlisted": True}
    holds(
        recorded, {"1": {"id": 1}, "2": {"id": 2, "silent": True} | unlisted, "3": {"id": 3, "busy": True} | unlisted}
    )
    with store.transaction(tenant) as tx:  # one key a batch: the busy one fails alone
        entry = tx.fetch_one(Id, _ENTRY, {"name": f"{recorded.hosted.package}.fetched"})
        assert entry is not None
        tx.insert(OPERATOR_SETTING, {"entry_id": entry.id, "setting": "fetch-batch-size", "value": "1"})
    first = claimed_read(store, tenant, recorded, "fetched")
    run_read(store, tenant, RunningTask(first, default_settings()), host, recorded)
    with store.transaction(tenant) as tx:
        tx.execute(_READY, {"id": first.id})
        again = claim(tx, default_settings(), kinds=["read"])
    assert again is not None

    run_read(store, tenant, RunningTask(again, default_settings()), host, recorded)

    assert sorted(asked(recorded)) == ["2", "3", "3"]  # 2 said nothing, noted; 3 failed for now, asked again


def test_a_key_said_nothing_of_whose_slice_the_read_has_no_version_open_is_no_progress_so_the_tries_run_out(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    """Its marker can't be stored, so it would be asked again on every try; counted as progress, the tries never ran out (#207 round 8)."""
    held_before(store, tenant, recorded, "fetched", (1, 2, 3))
    unlisted: dict[str, object] = {"unlisted": True}
    holds(
        recorded, {"1": {"id": 1}, "2": {"id": 2, "silent": True} | unlisted, "3": {"id": 3, "busy": True} | unlisted}
    )
    with store.transaction(tenant) as tx:  # one key a batch; record 2 in a slice the read opened no version of
        entry = tx.fetch_one(Id, _ENTRY, {"name": f"{recorded.hosted.package}.fetched"})
        assert entry is not None
        tx.insert(OPERATOR_SETTING, {"entry_id": entry.id, "setting": "fetch-batch-size", "value": "1"})
        elsewhere = ensure_partition(tx, entry.id, parse_scheme("shop"), {"shop": 2})
        tx.execute(
            "UPDATE fcon.record_state SET partition_id = %(partition_id)s"
            " WHERE tenant_id = %(tenant_id)s AND dataset_id = %(id)s AND key = '2'",
            {"partition_id": elsewhere.id, "id": entry.id},
        )
    task = claimed_read(store, tenant, recorded, "fetched")
    settings = default_settings()
    runs = 0

    while task is not None and runs <= settings.tries:
        run_read(store, tenant, RunningTask(task, settings), host, recorded)
        runs += 1
        with store.transaction(tenant) as tx:
            tx.execute(_READY, {"id": task.id})
            task = claim(tx, settings, kinds=["read"])

    assert (task, runs) == (None, settings.tries)  # the last try keeps what has no answer, and the read ends


def test_a_check_whose_connection_gives_no_token_keeps_its_read_for_the_next_try(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, monkeypatch: pytest.MonkeyPatch
):
    """The sign-in goes away between the list and the checks: the read waits for it, its list kept."""

    def signed_out(*_: object) -> WaitForSignIn:
        return WaitForSignIn(timedelta(minutes=1))

    monkeypatch.setattr(checks, "connection_values", signed_out)
    holds(recorded, {"1": {"id": 1}})

    claimed = read_once(store, tenant, recorded, host, "fetched")

    with store.transaction(tenant) as tx:
        kept = tx.fetch_one(Text, _LIST_ENDED, {"id": claimed.id})
    assert (state(store, tenant, claimed), kept) == ("queued", Text("1"))


def test_a_check_whose_host_crashes_keeps_its_read_for_the_next_try(
    store: Store, tenant: Context, recorded: HostedCode, host: Host
):
    """The host's process ends while it fetches what the list lacked: neither done, nor a time limit, nor a wait."""
    holds(recorded, {"1": {"id": 1}, "2": {"id": 2, "unlisted": True, "dies": True}})

    claimed = read_once(store, tenant, recorded, host, "fetched")

    with store.transaction(tenant) as tx:
        kept = tx.fetch_one(Text, _LIST_ENDED, {"id": claimed.id})
    assert (state(store, tenant, claimed), kept, deleted(store, tenant, claimed)) == ("queued", Text("1"), [])


def test_a_check_whose_write_raises_stops_its_host(
    store: Store, tenant: Context, recorded: HostedCode, host: Host, monkeypatch: pytest.MonkeyPatch
):
    listing = session.run_read

    def raising(*args: object) -> object:
        if cast(session.ReadRequest, args[4]).fetch is not None:
            raise StoreError("the database went away")
        return listing(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(session, "run_read", raising)
    holds(recorded, {"1": {"id": 1}})

    with pytest.raises(StoreError):
        read_once(store, tenant, recorded, host, "fetched")

    assert host.is_spent
