"""The package host's reads for an event seal (events-and-readiness, design decision 4): `events` and `fetch`.

A `read` frame of a pushed dataset carries, instead of a position, either the events (`events`:
their keys in its header, their records in its body, numbers exact), or the keys to fetch (`fetch`). Each block names
the keys it answers and the keys deleted; the records go through the dataset's transforms as on
any read. A fetch runs in batches of `fetch_batch_size`; a batch that raises is logged, its keys
left unanswered. The host is served in this process from frames written ahead, as in `test_host`.
"""

import io
import textwrap
import uuid
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

import pytest

from fcon_sdk.boundary.blocks import CrossingRecord, decode_block
from fcon_sdk.boundary.event_reads import EventRecord, events_body, events_of
from fcon_sdk.boundary.frames import Frame, ProtocolError, read_frame, write_frame
from fcon_sdk.boundary.host import serve

PUSHED = """
import json
import pathlib
import fcon_sdk as fc

ASKED = pathlib.Path(__file__).with_suffix(".asked")

class Shop(fc.Source):
    def fetch(self, ctx, keys):
        asked = json.loads(ASKED.read_text()) if ASKED.exists() else []
        ASKED.write_text(json.dumps(asked + [list(keys)]))
        if "13" in keys:
            raise ConnectionError("the shop is down")
        unasked = [{"order_id": 99, "status": "paid"}] if "16" in keys else []
        yield fc.Block([{"order_id": int(key), "status": "paid"} for key in keys if key not in ("12", "15")] + unasked,
                       deletes=[fc.Deleted(key) for key in keys if key == "12"]
                       + ([fc.Deleted("98")] if "16" in keys else []), last=True)

orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Events())

@orders.transform
def shouted(change, ctx):
    return fc.SourceChange(change.key, {**change.record, "status": change.record["status"].upper()})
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


class TestAFetchRead:
    def test_the_source_fetches_the_keys_in_batches_of_the_batch_size(self, package: WritePackage) -> None:
        module = package(PUSHED)

        host(read_task(module, fetch=["1", "2", "3"], fetch_batch_size=2), ACK, ACK)

        assert module.with_suffix(".asked").read_text() == '[["1", "2"], ["3"]]'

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

    def test_a_batch_that_raises_leaves_its_keys_unanswered(self, package: WritePackage) -> None:
        frames = host(read_task(package(PUSHED), fetch=["13", "14", "1"], fetch_batch_size=2), ACK, ACK)

        assert [each.header["answered"] for each in blocks(frames)] == [[], ["1"]]
        assert ending(frames)["outcome"] == "done"

    def test_a_batch_that_raises_is_logged_without_its_keys(self, package: WritePackage) -> None:
        frames = host(read_task(package(PUSHED), fetch=["13"], fetch_batch_size=2), ACK)

        (log,) = [frame for frame in frames if frame.type == "log"]
        assert log.header["message"] == "a fetch of 1 keys failed; they are fetched again later: ConnectionError"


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
