"""The package host's reads for an event seal (events-and-readiness, design decision 4): `events` and `fetch`.

A `read` frame of a pushed dataset carries, instead of a position, either the events (`events`:
their keys in its header, their records in its body, numbers exact), or the keys to fetch (`fetch`). Each block names
the keys it answers and the keys deleted; the records go through the dataset's transforms as on
any read. A fetch runs in batches of `fetch_batch_size`; a batch that raises is logged, its keys
left unanswered, and its block says which kind of failure it was (`failed`: for good, or for now
with the source's wait). The host is served in this process from frames written ahead, as in `test_host`.
"""

import io
import textwrap
import uuid
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest

from fcon_sdk.boundary.blocks import CrossingRecord, decode_block
from fcon_sdk.boundary.event_reads import EventRecord, events_body, events_of
from fcon_sdk.boundary.frames import Frame, ProtocolError, read_frame, write_frame
from fcon_sdk.boundary.host import serve

PUSHED = """
import json
import pathlib
from datetime import UTC, datetime, timedelta
import fcon_sdk as fc

ASKED = pathlib.Path(__file__).with_suffix(".asked")

class Shop(fc.Source):
    def fetch(self, ctx, keys):
        asked = json.loads(ASKED.read_text()) if ASKED.exists() else []
        ASKED.write_text(json.dumps(asked + [list(keys)]))
        if "13" in keys:
            raise ConnectionError("the shop is down")
        if "17" in keys:
            raise fc.Fail("the order is archived")
        if "18" in keys:
            raise TypeError("a bug in the source")
        if "19" in keys:
            raise fc.Retry(after=timedelta(hours=2))
        if "20" in keys:
            raise fc.Retry(reason="the shop is busy")
        if "22" in keys:  # a call counted (the shop is unreachable), then a failure whose reason no frame can spell
            try:
                ctx.http.request("GET", "http://127.0.0.1:1/", timeout_s=1)
            except fc.Retry:
                pass
            raise fc.Fail(ValueError("bad response"))
        unasked = [{"order_id": 99, "status": "paid"}] if "16" in keys else []
        yield fc.Block([{"order_id": int(key), "status": "paid"} for key in keys if key not in ("12", "15")] + unasked,
                       deletes=[fc.Deleted(key) for key in keys if key == "12"]
                       + ([fc.Deleted("98")] if "16" in keys else []), last=True,
                       closed_through=datetime(2026, 10, 19, tzinfo=UTC) if "21" in keys else None)

orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Events())

@orders.transform
def shouted(change, ctx):
    return fc.SourceChange(change.key, {**change.record, "status": change.record["status"].upper()})
"""

TABLE = """
import fcon_sdk as fc

class Store(fc.Source):
    def __init__(self, store):
        self.store = store

    def read(self, ctx, pos, partition=None):
        yield fc.Block(last=True)

    def fetch(self, ctx, keys):
        yield fc.Block([{"sale_id": int(key), "store": self.store} for key in keys], last=True)

table = fc.Slices("store", [fc.Slice("store-01", source=Store("one")), fc.Slice("store-02", source=Store("two"))])
orders = fc.Dataset("orders", table, key="sale_id", change=fc.Full())
"""

# A source whose fetch answers a key twice, in two blocks: the last answer counts (newest-version-wins, review 4).
TWICE = """
import fcon_sdk as fc

FIRST = {"30": "record", "31": "delete", "33": "record"}
THEN = {"30": "delete", "31": "record", "33": "dropped"}

def block(keys, said):
    records = [{"order_id": int(key), "drop": said[key] == "dropped"} for key in keys if said[key] != "delete"]
    return fc.Block(records, deletes=[fc.Deleted(key) for key in keys if said[key] == "delete"])

class Shop(fc.Source):
    def fetch(self, ctx, keys):
        if "32" in keys:
            yield fc.Block([{"order_id": 32}], deletes=[fc.Deleted("32")], last=True)
            return
        yield block(keys, FIRST)
        yield block(keys, THEN)

orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Events())

@orders.transform
def drop_marked(change, ctx):
    return fc.Skip if change.record["drop"] else change
"""

ACK: dict[str, object] = {"type": "ack", "cancel": False}

type WritePackage = Callable[[str], Path]


@pytest.fixture
def package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> WritePackage:
    """Writes a package module under a name of its own and gives its path."""
    monkeypatch.syspath_prepend(str(tmp_path))  # pyright: ignore[reportUnknownMemberType]  # pytest leaves its type open

    def write(code: str) -> Path:
        path = tmp_path / f"shop_events_{uuid.uuid4().hex}.py"
        path.write_text(textwrap.dedent(code), encoding="utf-8")
        return path

    return write


def read_task(module: Path, **changes: object) -> dict[str, object]:
    task: dict[str, object] = {
        "type": "read",
        "package": "shop-events",
        "contract": 1,
        "modules": [module.stem],
        "dataset": "orders",
        "position": None,
    }
    return task | changes


def events_read(module: Path, events: list[EventRecord], **changes: object) -> tuple[dict[str, object], bytes]:
    """A `read` frame handing these events over: their keys in its header, their records in its body."""
    spelled, body = events_body(events)
    return read_task(module, events=spelled, **changes), body


def host(*frames: dict[str, object] | tuple[dict[str, object], bytes]) -> list[Frame]:
    """Runs the host on these frames from the supervisor, and gives every frame it sent."""
    incoming = io.BytesIO()
    for frame in frames:
        header, body = frame if isinstance(frame, tuple) else (frame, b"")
        write_frame(incoming, header, body)
    incoming.seek(0)
    outgoing = io.BytesIO()
    serve(incoming, outgoing)
    outgoing.seek(0)
    return list(iter(lambda: read_frame(outgoing), None))


def blocks(frames: list[Frame]) -> list[Frame]:
    return [frame for frame in frames if frame.type == "block"]


def ending(frames: list[Frame]) -> dict[str, object]:
    (end,) = [frame for frame in frames if frame.type == "end"]
    return dict(end.header)


class TestAnEventsRead:
    def test_each_events_record_crosses_transformed(self, package: WritePackage) -> None:
        events = [EventRecord("1", {"order_id": 1, "status": "paid"})]

        (block,) = blocks(host(events_read(package(PUSHED), events), ACK))

        assert decode_block(block.body) == [CrossingRecord("1", {"order_id": 1, "status": "PAID"})]

    def test_an_events_numbers_cross_as_the_exact_decimals_sent(self, package: WritePackage) -> None:
        sent = {"order_id": 1, "status": "paid", "total": Decimal("12.10"), "share": Decimal("0.30000000000000004")}

        (block,) = blocks(host(events_read(package(PUSHED), [EventRecord("1", sent)]), ACK))

        [crossed] = decode_block(block.body)
        assert (crossed.record["total"], crossed.record["share"]) == (Decimal("12.10"), Decimal("0.30000000000000004"))

    def test_an_event_with_no_record_is_a_delete_of_its_key(self, package: WritePackage) -> None:
        events = [EventRecord("1", {"order_id": 1, "status": "paid"}), EventRecord("2", None)]

        (block,) = blocks(host(events_read(package(PUSHED), events), ACK))

        assert (block.header["deleted_keys"], block.header["answered"]) == (["2"], ["1", "2"])

    def test_an_events_field_sent_as_null_reaches_the_transforms(self) -> None:
        spelled, body = events_body([EventRecord("1", {"order_id": 1, "discount": None})])

        assert events_of(spelled, body) == (EventRecord("1", {"order_id": 1, "discount": None}),)  # pyright: ignore[reportArgumentType]  # the frame's JSON

    def test_a_field_another_event_has_stays_missing_from_an_event_without_it(self) -> None:
        events = [EventRecord("1", {"order_id": 1, "discount": 5}), EventRecord("2", {"order_id": 2})]

        spelled, body = events_body(events)

        assert events_of(spelled, body) == tuple(events)  # pyright: ignore[reportArgumentType]  # the frame's JSON

    def test_the_read_ends_done_once_every_event_crossed(self, package: WritePackage) -> None:
        events = [EventRecord(str(key), {"order_id": key, "status": "paid"}) for key in range(250)]

        frames = host(events_read(package(PUSHED), events), ACK, ACK, ACK)

        assert [len(each.header["answered"]) for each in blocks(frames)] == [100, 100, 50]  # type: ignore[arg-type]
        assert ending(frames)["outcome"] == "done"

    def test_an_events_block_gives_its_slices_labels(self, package: WritePackage) -> None:
        labelled = PUSHED.replace(
            'orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Events())',
            'orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Events(), partition=fc.ByKeyHash(2),'
            ' partition_labels=lambda values: {"bucket": "Half %s" % values["bucket"]})',
        )
        events = [EventRecord("1", {"order_id": 1, "status": "paid"})]

        (block,) = blocks(host(events_read(package(labelled), events), ACK))

        [given] = cast(list[dict[str, dict[str, object]]], block.header["labels"])  # the frame's JSON
        assert given["labels"] == {"bucket": f"Half {given['values']['bucket']}"}


class TestAFetchRead:
    def test_the_source_fetches_the_keys_in_batches_of_the_batch_size(self, package: WritePackage) -> None:
        module = package(PUSHED)

        host(read_task(module, fetch=["1", "2", "3"], fetch_batch_size=2), ACK, ACK)

        assert module.with_suffix(".asked").read_text() == '[["1", "2"], ["3"]]'

    def test_a_slice_of_a_table_fetches_through_its_rows_source(self, package: WritePackage) -> None:
        """Newest-version-wins, design decision 7: a complete read of a table's slice checks what it lacked there."""
        partition = {"values": {"store": "store-02"}, "starts_at": None, "ends_at": None}
        task = read_task(package(TABLE), fetch=["7"], fetch_batch_size=10, partition=partition)

        (block,) = blocks(host(task, ACK))

        assert [each.record for each in decode_block(block.body)] == [{"sale_id": 7, "store": "store-02"}]

    def test_a_fetched_record_crosses_transformed(self, package: WritePackage) -> None:
        (block,) = blocks(host(read_task(package(PUSHED), fetch=["1"], fetch_batch_size=10), ACK))

        assert decode_block(block.body) == [CrossingRecord("1", {"order_id": 1, "status": "PAID"})]

    def test_a_key_the_source_did_not_find_is_deleted(self, package: WritePackage) -> None:
        (block,) = blocks(host(read_task(package(PUSHED), fetch=["1", "12"], fetch_batch_size=10), ACK))

        assert (block.header["deleted_keys"], block.header["answered"]) == (["12"], ["1", "12"])

    def test_a_key_the_source_neither_returned_nor_deleted_is_unanswered(self, package: WritePackage) -> None:
        (block,) = blocks(host(read_task(package(PUSHED), fetch=["1", "15", "12"], fetch_batch_size=10), ACK))

        assert block.header["answered"] == ["1", "12"]

    def test_a_fetched_record_of_a_key_not_asked_for_is_left_out(self, package: WritePackage) -> None:
        (block,) = blocks(host(read_task(package(PUSHED), fetch=["16"], fetch_batch_size=10), ACK))

        assert decode_block(block.body) == [CrossingRecord("16", {"order_id": 16, "status": "PAID"})]

    def test_a_fetched_delete_of_a_key_not_asked_for_is_left_out(self, package: WritePackage) -> None:
        (block,) = blocks(host(read_task(package(PUSHED), fetch=["16"], fetch_batch_size=10), ACK))

        assert block.header["deleted_keys"] == []

    @pytest.mark.parametrize(
        ("key", "crossed", "deleted"),
        [("30", [], ["30"]), ("31", ["31"], []), ("33", [], [])],
        ids=["a record then a delete", "a delete then a record", "a record then one the transforms skip"],
    )
    def test_a_key_a_fetch_answers_twice_takes_its_last_answer(
        self, package: WritePackage, key: str, crossed: list[str], deleted: list[str]
    ) -> None:
        (block,) = blocks(host(read_task(package(TWICE), fetch=[key], fetch_batch_size=10), ACK))

        assert ([each.source_key for each in decode_block(block.body)], block.header["deleted_keys"]) == (
            crossed,
            deleted,
        )

    def test_a_fetched_block_that_gives_and_deletes_one_key_fails_its_batch(self, package: WritePackage) -> None:
        (block,) = blocks(host(read_task(package(TWICE), fetch=["32"], fetch_batch_size=10), ACK))

        assert failed_keys(block) == ["32"]

    def test_a_fetch_closed_through_a_time_says_so_in_its_block(self, package: WritePackage) -> None:
        (block,) = blocks(host(read_task(package(PUSHED), fetch=["21"], fetch_batch_size=10), ACK))

        assert block.header["closed_through"] == "2026-10-19T00:00:00+00:00"

    def test_a_batch_that_raises_leaves_its_keys_unanswered(self, package: WritePackage) -> None:
        frames = host(read_task(package(PUSHED), fetch=["13", "14", "1"], fetch_batch_size=2), ACK, ACK)

        assert [each.header["answered"] for each in blocks(frames)] == [[], ["1"]]
        assert ending(frames)["outcome"] == "done"

    def test_a_batch_that_raises_is_logged_without_its_keys(self, package: WritePackage) -> None:
        frames = host(read_task(package(PUSHED), fetch=["13"], fetch_batch_size=2), ACK)

        (log,) = [frame for frame in frames if frame.type == "log"]
        assert log.header["message"] == "a fetch of 1 keys failed; they are fetched again later: ConnectionError"

    def test_a_batch_that_fetched_names_no_failure(self, package: WritePackage) -> None:
        (block,) = blocks(host(read_task(package(PUSHED), fetch=["1"], fetch_batch_size=10), ACK))

        assert block.header["failed"] is None

    def test_a_batch_that_raises_names_its_keys_as_failed(self, package: WritePackage) -> None:
        frames = host(read_task(package(PUSHED), fetch=["13", "14", "1"], fetch_batch_size=2), ACK, ACK)

        assert [failed_keys(each) for each in blocks(frames)] == [["13", "14"], None]

    def test_a_batch_failing_with_fail_failed_for_good_with_its_reason(self, package: WritePackage) -> None:
        (block,) = blocks(host(read_task(package(PUSHED), fetch=["17"], fetch_batch_size=10), ACK))

        assert failure(block) == ("lasting", "the order is archived")

    def test_a_fetch_whose_block_cannot_be_sent_still_reports_its_calls(self, package: WritePackage) -> None:
        """Adversarial round 8, L1-1: else its end reports none, and the supervisor gives back a call made."""
        frames = host(read_task(package(PUSHED), fetch=["22"], fetch_batch_size=10))  # its block never goes

        assert ending(frames)["calls"] == 1

    def test_a_batch_failing_with_a_programming_error_failed_for_good(self, package: WritePackage) -> None:
        (block,) = blocks(host(read_task(package(PUSHED), fetch=["18"], fetch_batch_size=10), ACK))

        assert failure(block)[0] == "lasting"

    def test_a_batch_failing_with_an_unknown_error_failed_for_now(self, package: WritePackage) -> None:
        (block,) = blocks(host(read_task(package(PUSHED), fetch=["13"], fetch_batch_size=10), ACK))

        assert failure(block)[0] == "passing"

    @pytest.mark.parametrize(
        ("key", "reason"),
        [("13", "ConnectionError: the shop is down"), ("18", "TypeError: a bug in the source")],
        ids=["unknown", "programming"],
    )
    def test_a_batch_failing_with_an_error_names_it_in_one_line(
        self, package: WritePackage, key: str, reason: str
    ) -> None:
        (block,) = blocks(host(read_task(package(PUSHED), fetch=[key], fetch_batch_size=10), ACK))

        assert failure(block)[1] == reason

    def test_a_batch_asking_to_retry_failed_for_now_with_its_reason(self, package: WritePackage) -> None:
        (block,) = blocks(host(read_task(package(PUSHED), fetch=["20"], fetch_batch_size=10), ACK))

        assert failure(block) == ("passing", "the shop is busy")

    def test_a_batch_asking_to_retry_after_a_wait_names_the_wait(self, package: WritePackage) -> None:
        (block,) = blocks(host(read_task(package(PUSHED), fetch=["19"], fetch_batch_size=10), ACK))

        assert cast(dict[str, object], block.header["failed"])["retry_after_s"] == 7200

    def test_a_batch_failing_for_good_is_logged_as_set_aside(self, package: WritePackage) -> None:
        frames = host(read_task(package(PUSHED), fetch=["17"], fetch_batch_size=2), ACK)

        (log,) = [frame for frame in frames if frame.type == "log"]
        assert log.header["message"] == "a fetch of 1 keys failed for good; they are set aside: Fail"


def failed_keys(block: Frame) -> object:
    """The keys a block names as its batch's that failed, None when its batch fetched."""
    failed = block.header["failed"]
    return None if failed is None else cast(dict[str, object], failed)["keys"]


def failure(block: Frame) -> tuple[object, object]:
    """The outcome and reason a block gives its failing batch."""
    failed = cast(dict[str, object], block.header["failed"])
    return failed["outcome"], failed["reason"]


OUT_OF_MEMORY = """
import fcon_sdk as fc

class Shop(fc.Source):
    def fetch(self, ctx, keys):
        raise MemoryError
        yield

orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Events())
"""


class TestTheProtocol:
    @pytest.mark.parametrize(
        "events",
        [{"key": "1"}, [{"deleted": False}], [{"key": "1", "deleted": False}]],
        ids=["not a list", "no key", "no record in the body"],
    )
    def test_events_spelled_wrong_break_the_protocol(self, package: WritePackage, events: object) -> None:
        with pytest.raises(ProtocolError):
            host(read_task(package(PUSHED), events=events))

    def test_an_events_nulls_spelled_wrong_break_the_protocol(self, package: WritePackage) -> None:
        header, body = events_read(package(PUSHED), [EventRecord("1", {"order_id": 1, "status": "paid"})])
        header["events"] = [{"key": "1", "deleted": False, "nulls": "status"}]

        with pytest.raises(ProtocolError, match="nulls"):
            host((header, body))

    def test_a_stop_ends_the_read_with_nothing_more_said(self, package: WritePackage) -> None:
        frames = host(read_task(package(PUSHED), fetch=["1", "2"], fetch_batch_size=1), {"type": "stop"})

        assert [frame.type for frame in frames] == ["block"]

    def test_a_block_answered_with_anything_but_an_ack_breaks_the_protocol(self, package: WritePackage) -> None:
        with pytest.raises(ProtocolError, match="answered with lookup_result"):
            host(read_task(package(PUSHED), fetch=["1"], fetch_batch_size=1), {"type": "lookup_result"})

    def test_a_block_over_the_cap_ends_the_read_lasting(self, package: WritePackage) -> None:
        events = [EventRecord("1", {"order_id": 1, "status": "x" * 2_000})]

        frames = host(events_read(package(PUSHED), events, block_cap=1_000))

        assert ending(frames)["outcome"] == "lasting"

    def test_a_fetch_out_of_memory_ends_the_host(self, package: WritePackage) -> None:
        with pytest.raises(SystemExit):
            host(read_task(package(OUT_OF_MEMORY), fetch=["1"], fetch_batch_size=1))
