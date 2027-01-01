"""The package host, served in this process from frames written ahead (host-boundary tasks 2, 3 and 4; engine-tasks 3.6).

The supervisor's answers are written into the host's input before it runs: the host reads them
in order, as it would from a pipe. Each test writes a package module of its own. The host as a
real process (its environment, its output, its exit) is tested with the supervisor's side.
"""

import io
import textwrap
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import timedelta
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast

import pytest

from fcon_sdk.boundary.blocks import CrossingRecord, decode_block, encode_block
from fcon_sdk.boundary.delivering import CrossingOutcome, decode_outcomes, encode_changes
from fcon_sdk.boundary.frames import Frame, ProtocolError, read_frame, write_frame
from fcon_sdk.boundary.host import OUT_OF_MEMORY_EXIT, TOO_LATE, serve
from fcon_sdk.boundary.secrets import Redactor, secrets_for_task
from fcon_sdk.boundary.web import CallMeter, WebAnswer, WebClient
from fcon_sdk.changes import Change, Retry
from fcon_sdk.values import JsonValue

TOKEN = "tok-3f9a-secret"

PACKAGE = """
import fcon_sdk as fc

class ShopSettings(fc.Settings):
    token: fc.Secret = fc.Secret("shop_token")
    region: str = "eu"

class Shop(fc.Source):
    settings = ShopSettings

    def read(self, ctx, pos, partition=None):
        ctx.log.info("reading from %s with %s", pos, ctx.settings.token.reveal())
        yield fc.Block([{"order_id": 1, "amount": 10, "note": "token " + ctx.settings.token.reveal()},
                        {"order_id": 2, "amount": "ten"}], cursor=2)
        yield fc.Block([{"order_id": 3, "amount": 30}], cursor=3, deletes=[fc.Deleted("9")], last=True)

orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Full(), shape={"order_id": int, "amount": int})

@orders.transform
def add_region(change, ctx):
    return fc.SourceChange(change.key, {**change.record, "region": ctx.settings.region})
"""

# A pushed dataset in two buckets of its key's hash, whose source lists every record: 1001 and 1002 hash to
# bucket 1, 1003 to bucket 0.
LISTING = """
import fcon_sdk as fc

class Shop(fc.Source):
    def read(self, ctx, pos, partition=None):
        raise AssertionError("a listing read never reads")

    def list_all(self, ctx):
        yield fc.Block([{"order_id": 1001}, {"order_id": 1002}, {"order_id": 1003}], last=True)

orders = fc.Dataset("orders", source=Shop(), key="order_id", partition=fc.ByKeyHash(2), change=fc.Events())
"""

type WritePackage = Callable[[str], str]


@pytest.fixture
def package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> WritePackage:
    """Writes a package module under a name of its own and gives the name."""
    monkeypatch.syspath_prepend(str(tmp_path))  # pyright: ignore[reportUnknownMemberType]  # pytest leaves its type open

    def write(code: str) -> str:
        name = f"shop_flows_{uuid.uuid4().hex}"
        (tmp_path / f"{name}.py").write_text(textwrap.dedent(code), encoding="utf-8")
        return name

    return write


def read_task(module: str, **changes: object) -> dict[str, object]:
    task: dict[str, object] = {
        "type": "read",
        "package": "shop-flows",
        "contract": 1,
        "modules": [module],
        "dataset": "orders",
        "position": 1,
        "settings": {"environment": {"region": "in"}},
        "secrets": {"shop_token": TOKEN},
    }
    return task | changes


ACK: dict[str, object] = {"type": "ack", "cancel": False}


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


def gives(block: str) -> str:
    """A package whose source yields one block, made with these arguments."""
    return f"""
import fcon_sdk as fc

class Shop(fc.Source):
    def read(self, ctx, pos, partition=None):
        yield fc.Block({block})

orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Full())
"""


def without_logs(frames: list[Frame]) -> list[Frame]:
    return [frame for frame in frames if frame.type != "log"]


def ending(frames: list[Frame]) -> dict[str, JsonValue]:
    (end,) = [frame for frame in frames if frame.type == "end"]
    return end.header


class TestARead:
    def test_each_block_crosses_transformed_with_its_source_keys_and_the_read_ends_done(
        self, package: WritePackage
    ) -> None:
        frames = without_logs(host(read_task(package(PACKAGE)), ACK, ACK))

        first, second, end = frames
        assert first.header == {
            "type": "block",
            "cursor": 2,
            "deletes": 0,
            "last": False,
            "read": 2,
            "calls": 0,
            "last_answers": True,
        }
        assert decode_block(first.body) == [
            CrossingRecord("1", {"order_id": 1, "amount": 10, "note": "token ****", "region": "in"}),
            CrossingRecord(
                "2",
                {"order_id": 2, "amount": "ten", "note": None, "region": "in"},
                "amount is a text, not a whole number",
            ),
        ]
        assert (second.header["deletes"], second.header["deleted_keys"], second.header["last"]) == (1, ["9"], True)
        assert end.header == {"type": "end", "outcome": "done", "complete": True, "calls": 0}

    def test_the_connectors_log_lines_reach_the_supervisor_with_the_secret_masked(self, package: WritePackage) -> None:
        (log,) = [frame for frame in host(read_task(package(PACKAGE)), ACK, ACK) if frame.type == "log"]

        assert log.header == {
            "type": "log",
            "level": "INFO",
            "logger": "fcon.flow.orders",
            "message": "reading from 1 with ****",
        }

    def test_a_log_line_or_a_reason_too_long_for_a_header_is_cut_not_fatal(self, package: WritePackage) -> None:
        module = package("""
            import fcon_sdk as fc
            class Shop(fc.Source):
                def read(self, ctx, pos, partition=None):
                    ctx.log.info("got %s", "x" * 100_000)
                    raise fc.Fail("y" * 100_000)
                    yield
            orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Full())
        """)

        log, end = host(read_task(module))

        assert (len(str(log.header["message"])), end.header["outcome"]) == (8_192, "lasting")
        assert len(str(end.header["reason"])) == 8_192

    def test_the_host_waits_for_the_supervisors_answer_before_reading_on(self, package: WritePackage) -> None:
        with pytest.raises(ProtocolError, match="the supervisor closed the wire"):
            host(read_task(package(PACKAGE)))

    def test_a_stop_ends_the_task_with_nothing_more_said(self, package: WritePackage) -> None:
        frames = without_logs(host(read_task(package(PACKAGE)), {"type": "stop", "reason": "the lease was lost"}))

        assert [frame.type for frame in frames] == ["block"]

    def test_a_cancel_stops_the_read_at_the_block_boundary(self, package: WritePackage) -> None:
        frames = without_logs(host(read_task(package(PACKAGE)), {"type": "ack", "cancel": True}))

        assert [frame.type for frame in frames] == ["block", "end"]
        assert ending(frames) == {"type": "end", "outcome": "cancelled", "complete": False, "calls": 0}

    def test_a_read_that_ends_without_its_last_block_is_incomplete(self, package: WritePackage) -> None:
        module = package("""
            import fcon_sdk as fc
            class Shop(fc.Source):
                def read(self, ctx, pos, partition=None):
                    yield fc.Block([{"order_id": 1}], cursor=1)
            orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Full())
        """)

        assert ending(host(read_task(module), ACK))["complete"] is False

    def test_a_skipped_record_does_not_cross_and_a_record_without_its_key_crosses_set_aside(
        self, package: WritePackage
    ) -> None:
        module = package("""
            import fcon_sdk as fc
            class Shop(fc.Source):
                def read(self, ctx, pos, partition=None):
                    yield fc.Block([{"order_id": 1}, {"order_id": 2}, {"amount": 5}], last=True)
            orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Full())
            @orders.transform
            def drop_first(change, ctx):
                return fc.Skip if change.key == "1" else change
        """)

        (block, _) = host(read_task(module), ACK)

        assert decode_block(block.body) == [
            CrossingRecord("2", {"order_id": 2, "amount": None}),  # a field a record lacks is null in its row
            CrossingRecord("", {"order_id": None, "amount": 5}, "the record has no order_id, the dataset's key"),
        ]

    def test_a_block_says_its_host_keeps_each_keys_last_answer(self, package: WritePackage) -> None:
        """The owner, 27-Dec-2026: a fetching dataset refuses a block of a host that does not say so."""
        frames = host(read_task(package(PACKAGE)), ACK, ACK)

        assert [frame.header["last_answers"] for frame in frames if frame.type == "block"] == [True, True]

    def test_a_block_names_the_keys_its_transforms_skipped_so_a_complete_read_counts_them_read(
        self, package: WritePackage
    ) -> None:
        module = package("""
            import fcon_sdk as fc
            class Shop(fc.Source):
                def read(self, ctx, pos, partition=None):
                    yield fc.Block([{"order_id": 1}, {"order_id": 2}], last=True)
            orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Full())
            @orders.transform
            def drop_first(change, ctx):
                return fc.Skip if change.key == "1" else change
        """)

        (block, _) = host(read_task(module), ACK)

        assert block.header["skipped"] == ["1"]

    SKIPS_LONG_KEYS = """
        import fcon_sdk as fc
        class Shop(fc.Source):
            def read(self, ctx, pos, partition=None):
                yield fc.Block([{"order_id": f"{n:03}" + "k" * 127} for n in range(500)], cursor=7, last=True)
        orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Full())
        @orders.transform
        def skip_every_order(change, ctx):
            return fc.Skip
    """

    def test_skipped_keys_more_than_a_header_takes_cross_in_frames_before_the_blocks_own(
        self, package: WritePackage
    ) -> None:
        """Check of round 5, level 2.2: whatever key a dataset gives, the host splits what its header can't take."""
        frames = host(read_task(package(self.SKIPS_LONG_KEYS)), *[ACK] * 5)

        blocks = [frame.header for frame in frames if frame.type == "block"]
        assert (
            [key for each in blocks for key in cast(list[str], each.get("skipped", []))],
            [(each["cursor"], each["last"]) for each in blocks][-2:],
            frames[-1].header["outcome"],
        ) == ([f"{n:03}" + "k" * 127 for n in range(500)], [(None, False), (7, True)], "done")

    def test_a_stop_after_a_frame_of_skipped_keys_ends_the_read(self, package: WritePackage) -> None:
        frames = without_logs(
            host(read_task(package(self.SKIPS_LONG_KEYS)), {"type": "stop", "reason": "the lease was lost"})
        )

        assert [frame.type for frame in frames] == ["block"]

    @pytest.mark.parametrize(
        ("records", "crossed", "skipped"),
        [
            ('[{"order_id": 1, "amount": 12}, {"order_id": 1, "drop": True}]', [], ["1"]),
            ('[{"order_id": 1, "drop": True}, {"order_id": 1, "amount": 12}]', ["1"], []),
        ],
        ids=["a usable copy then a skipped one", "a skipped copy then a usable one"],
    )
    def test_a_key_given_twice_in_a_block_crosses_as_its_last_copy_alone(
        self, package: WritePackage, records: str, crossed: list[str], skipped: list[str]
    ) -> None:
        module = package(f"""
            import fcon_sdk as fc
            class Shop(fc.Source):
                def read(self, ctx, pos, partition=None):
                    yield fc.Block({records} + [{{"order_id": 2}}], last=True)
            orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Full())
            @orders.transform
            def drop_marked(change, ctx):
                return fc.Skip if change.record.get("drop") else change
        """)

        (block, _) = host(read_task(module), ACK)

        crossing_keys = [each.source_key for each in decode_block(block.body)]
        assert (crossing_keys, block.header.get("skipped", [])) == ([*crossed, "2"], skipped)

    def test_a_usable_copy_followed_by_one_that_fails_its_shape_crosses_set_aside(self, package: WritePackage) -> None:
        module = package("""
            import fcon_sdk as fc
            class Shop(fc.Source):
                def read(self, ctx, pos, partition=None):
                    yield fc.Block([{"order_id": 1, "amount": 12}, {"order_id": 1, "amount": "ten"}], last=True)
            orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Full(), shape={"order_id": int, "amount": int})
        """)

        (block, _) = host(read_task(module), ACK)

        assert [(each.source_key, each.invalid is not None) for each in decode_block(block.body)] == [("1", True)]

    def test_a_deleted_key_crosses_masked_as_the_record_it_names_does(self, package: WritePackage) -> None:
        module = package(gives(f'[], deletes=[fc.Deleted("{TOKEN}")], last=True'))

        (block, _) = host(read_task(module), ACK)

        assert block.header["deleted_keys"] == ["****"]

    def test_a_block_that_gives_a_record_and_deletes_it_fails_the_read(self, package: WritePackage) -> None:
        module = package(gives('[{"order_id": 1}, {"order_id": 2}], deletes=[fc.Deleted("2")], last=True'))

        assert ending(host(read_task(module)))["reason"] == (
            "a block both gives and deletes 1 of its records: give each record's last state only, or a block for each"
        )

    def test_more_deletes_than_a_frame_can_name_fail_the_read_naming_the_fix(self, package: WritePackage) -> None:
        module = package(gives('[], deletes=[fc.Deleted(f"{n:0100}") for n in range(700)], last=True'))

        end = ending(host(read_task(module)))

        assert (end["outcome"], end["reason"]) == (
            "lasting",
            "a block deletes 700 records, more than the 32768 bytes of keys one may name: yield smaller blocks",
        )

    def test_a_record_a_transform_cannot_take_crosses_set_aside_with_the_reason(self, package: WritePackage) -> None:
        module = package("""
            import fcon_sdk as fc
            class Shop(fc.Source):
                def read(self, ctx, pos, partition=None):
                    yield fc.Block([{"order_id": 1, "read_at": ctx.clock().tzname()}], last=True)
            orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Full())
            @orders.transform
            def broken(change, ctx):
                raise ValueError("no rate for " + change.record["read_at"])
        """)

        (block, _) = host(read_task(module), ACK)

        assert decode_block(block.body) == [
            CrossingRecord(
                "1", {"order_id": 1, "read_at": "UTC"}, "a dataset transform failed: ValueError: no rate for UTC"
            )
        ]

    def test_a_transforms_error_holding_the_secret_crosses_masked(self, package: WritePackage) -> None:
        module = package(
            PACKAGE
            + """
@orders.transform
def broken(change, ctx):
    raise ValueError("bad token " + ctx.settings.token.reveal())
"""
        )

        (block, *_) = without_logs(host(read_task(module), ACK, ACK))

        assert {each.invalid for each in decode_block(block.body)} == {
            "a dataset transform failed: ValueError: bad token ****"
        }

    def test_a_slice_read_gets_its_partition(self, package: WritePackage) -> None:
        module = package("""
            import fcon_sdk as fc
            class Shop(fc.Source):
                def read(self, ctx, pos, partition=None):
                    yield fc.Block([{"order_id": 1, "slice": repr(partition)}], last=True)
            orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Full())
        """)
        partition = {"values": {"day": "2026-10-18"}, "starts_at": "2026-10-18T00:00:00+00:00", "ends_at": None}

        (block, _) = host(read_task(module, partition=partition), ACK)

        (record,) = decode_block(block.body)
        assert record.record["slice"] == (
            "Partition(values={'day': '2026-10-18'}, starts_at=datetime.datetime(2026, 10, 18, 0, 0, "
            "tzinfo=datetime.timezone.utc), ends_at=None)"
        )

    def test_a_block_closed_through_a_time_says_so_in_its_frame(self, package: WritePackage) -> None:
        module = package("""
            from datetime import UTC, datetime
            import fcon_sdk as fc
            class Shop(fc.Source):
                def read(self, ctx, pos, partition=None):
                    yield fc.Block([{"order_id": 1}], last=True, closed_through=datetime(2026, 10, 19, tzinfo=UTC))
            orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Full())
        """)

        (block, _) = host(read_task(module), ACK)

        assert block.header["closed_through"] == "2026-10-19T00:00:00+00:00"

    def test_a_read_asked_to_list_all_lists_every_record_instead_of_reading(self, package: WritePackage) -> None:
        module = package(LISTING)

        (block, _) = host(read_task(module, list_all=True, position=None), ACK)

        assert [each.record["order_id"] for each in decode_block(block.body)] == [1001, 1002, 1003]

    def test_a_listing_read_closes_nothing_though_its_source_says_so(self, package: WritePackage) -> None:
        module = package("""
            from datetime import UTC, datetime
            import fcon_sdk as fc
            class Shop(fc.Source):
                def read(self, ctx, pos, partition=None):
                    yield fc.Block(last=True)
                def list_all(self, ctx):
                    yield fc.Block([{"order_id": 1}], last=True, closed_through=datetime(2026, 10, 19, tzinfo=UTC))
            orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Events())
        """)

        (block, _) = host(read_task(module, list_all=True, position=None), ACK)

        assert "closed_through" not in block.header  # one bucket's read must not close the whole dataset

    def test_a_slice_listed_keeps_only_its_own_records(self, package: WritePackage) -> None:
        partition = {"values": {"bucket": 0}, "starts_at": None, "ends_at": None}

        (block, _) = host(read_task(package(LISTING), list_all=True, position=None, partition=partition), ACK)

        assert [each.record["order_id"] for each in decode_block(block.body)] == [1003]

    def test_a_slice_of_a_table_is_read_through_its_rows_source(self, package: WritePackage) -> None:
        module = package("""
            import fcon_sdk as fc
            class Pos(fc.Source):
                def __init__(self, system):
                    self.system = system
                def read(self, ctx, pos, partition=None):
                    yield fc.Block([{"order_id": 1, "system": self.system}], last=True)
            stores = fc.Slices("store", [fc.Slice("store-01", source=Pos("a")), fc.Slice("store-02", source=Pos("b"))])
            orders = fc.Dataset("orders", source=stores, key="order_id", change=fc.Full())
        """)
        partition = {"values": {"store": "store-02"}, "starts_at": None, "ends_at": None}

        (block, _) = host(read_task(module, partition=partition), ACK)

        (record,) = decode_block(block.body)
        assert record.record["system"] == "b"

    def test_a_record_read_through_a_row_belongs_to_that_row(self, package: WritePackage) -> None:
        module = package("""
            import fcon_sdk as fc
            class Pos(fc.Source):
                def read(self, ctx, pos, partition=None):
                    yield fc.Block([{"order_id": 1, "store": "store-09"}, {"order_id": 2}], last=True)
            stores = fc.Slices("store", [fc.Slice("store-01", source=Pos())])
            orders = fc.Dataset("orders", source=stores, key="order_id", change=fc.Full())
        """)
        partition = {"values": {"store": "store-01"}, "starts_at": None, "ends_at": None}

        (block, _) = host(read_task(module, partition=partition), ACK)

        assert [each.record["store"] for each in decode_block(block.body)] == ["store-01", "store-01"]

    def test_a_shape_check_asked_to_fail_the_version_fails_the_read_naming_the_key(self, package: WritePackage) -> None:
        module = package(
            PACKAGE.replace(
                'shape={"order_id": int, "amount": int}', 'shape={"amount": int}, on_invalid="fail_version"'
            )
        )

        assert ending(host(read_task(module))) == {
            "type": "end",
            "outcome": "lasting",
            "reason": "the shape check failed the read: record 2: amount is a text, not a whole number",
            "key": "2",
            "calls": 0,
        }

    def test_a_block_over_the_cap_fails_the_read_naming_the_fix(self, package: WritePackage) -> None:
        end = ending(host(read_task(package(PACKAGE), block_cap=100)))

        assert end["outcome"] == "lasting"
        assert "bytes is over the cap of 100: yield smaller blocks" in str(end["reason"])


def failing_source(raised: str) -> str:
    return f"""
        import fcon_sdk as fc
        from datetime import timedelta
        class Settings(fc.Settings):
            token: fc.Secret = fc.Secret("shop_token")
            region: str = "eu"
        class Shop(fc.Source):
            settings = Settings
            def read(self, ctx, pos, partition=None):
                secret = ctx.settings.token.reveal()
                raise {raised}
                yield
        orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Full())
    """


class TestHowAReadEnds:
    def test_retry_is_passing_with_its_wait(self, package: WritePackage) -> None:
        module = package(failing_source('fc.Retry(timedelta(seconds=90), "busy with " + secret)'))

        assert ending(host(read_task(module))) == {
            "type": "end",
            "outcome": "passing",
            "reason": "busy with ****",
            "retry_after_s": 90.0,
            "calls": 0,
        }

    def test_a_bare_retry_says_the_source_asked_to_try_again(self, package: WritePackage) -> None:
        end = ending(host(read_task(package(failing_source("fc.Retry()")))))

        assert (end["outcome"], end["reason"], end["retry_after_s"]) == (
            "passing",
            "the source asked to try again",
            None,
        )

    def test_an_unclassified_error_is_passing_with_its_traceback(self, package: WritePackage) -> None:
        end = ending(host(read_task(package(failing_source('ConnectionError("refused for " + secret)')))))

        assert end["outcome"] == "passing"
        assert "Traceback" in str(end["reason"])
        assert "ConnectionError: refused for ****" in str(end["reason"])
        assert TOKEN not in str(end)

    def test_a_block_that_cannot_be_sent_still_reports_the_calls_made_for_it(
        self, package: WritePackage, web_api: str
    ) -> None:
        """Adversarial round 7, L1-1: else its end reports none, and the supervisor gives back calls already made."""
        module = package(f"""
            import fcon_sdk as fc
            class Shop(fc.Source):
                def read(self, ctx, pos, partition=None):
                    ctx.http.request("GET", "{web_api}/status/200")
                    yield fc.Block([{{"order_id": 1}}], last=object())
            orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Full())
        """)

        assert ending(host(read_task(module)))["calls"] == 1

    def test_fail_is_lasting(self, package: WritePackage) -> None:
        end = ending(host(read_task(package(failing_source('fc.Fail("the table is gone")')))))

        assert end == {"type": "end", "outcome": "lasting", "reason": "the table is gone", "calls": 0}

    @pytest.mark.parametrize("error", ["TypeError", "KeyError", "AttributeError", "NameError"])
    def test_a_programming_error_is_lasting_with_its_traceback(self, package: WritePackage, error: str) -> None:
        end = ending(host(read_task(package(failing_source(f'{error}("bad code near " + secret)')))))

        assert end["outcome"] == "lasting"
        assert f"{error}: " in str(end["reason"])
        assert TOKEN not in str(end)

    def test_a_contract_the_library_does_not_support_is_lasting(self, package: WritePackage) -> None:
        end = ending(host(read_task(package(PACKAGE), contract=9)))

        assert end["outcome"] == "lasting"
        assert str(end["reason"]).startswith("contract-not-supported: shop-flows: the package targets contract 9")

    def test_a_package_that_cannot_be_imported_is_lasting(self, package: WritePackage) -> None:
        end = ending(host(read_task(package("import not_installed_anywhere"))))

        assert str(end["reason"]).startswith("import-failed: ")

    def test_a_dataset_the_package_does_not_declare_is_lasting(self, package: WritePackage) -> None:
        end = ending(host(read_task(package(PACKAGE), dataset="invoices")))

        assert end["reason"] == (
            "dataset-not-declared: shop-flows: the package declares no dataset invoices. "
            "Install the package version that declares it."
        )

    def test_a_secret_not_handed_over_is_lasting(self, package: WritePackage) -> None:
        end = ending(host(read_task(package(PACKAGE), secrets={})))

        assert str(end["reason"]).startswith("secret-without-value: ")

    def test_running_out_of_memory_is_reported_as_a_crash_before_the_host_exits(self, package: WritePackage) -> None:
        incoming, outgoing = io.BytesIO(), io.BytesIO()
        write_frame(incoming, read_task(package(failing_source("MemoryError()"))))
        incoming.seek(0)

        with pytest.raises(SystemExit) as exited:
            serve(incoming, outgoing)

        outgoing.seek(0)
        assert read_frame(outgoing) == Frame({"type": "crash", "kind": "out_of_memory"})
        assert exited.value.code == OUT_OF_MEMORY_EXIT


LOOKING_UP = """
    import fcon_sdk as fc
    class Shop(fc.Source):
        def read(self, ctx, pos, partition=None):
            yield fc.Block([{"order_id": 1, "customer": "c1"}, {"order_id": 2, "customer": "c1"}])
            yield fc.Block([{"order_id": 3, "customer": "c1"}], last=True)
    orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Full())
    @orders.transform
    def add_name(change, ctx):
        customers = ctx.lookup("customers")
        found = customers.get_many(["c1", "c2"])
        name = customers.get(change.record["customer"])["name"]
        return fc.SourceChange(change.key, {**change.record, "name": name, "c2": found["c2"]})
"""


def found_customers() -> tuple[dict[str, object], bytes]:
    return {"type": "lookup_result"}, encode_block([CrossingRecord("c1", {"id": "c1", "name": "Ada"})])


class TestLookups:
    def test_a_lookup_asks_once_per_block_and_keeps_the_answers_until_the_boundary(self, package: WritePackage) -> None:
        frames = host(read_task(package(LOOKING_UP)), found_customers(), ACK, found_customers(), ACK)

        assert [frame.type for frame in frames] == ["lookup", "block", "lookup", "block", "end"]
        assert frames[0].header == {"type": "lookup", "dataset": "customers", "keys": ["c1", "c2"]}
        assert [each.record["name"] for each in decode_block(frames[1].body)] == ["Ada", "Ada"]
        assert decode_block(frames[1].body)[0].record["c2"] is None

    def test_a_lookup_the_supervisor_cannot_answer_fails_the_transform_naming_why(self, package: WritePackage) -> None:
        refused: tuple[dict[str, object], bytes] = (
            {"type": "lookup_failed", "reason": "no dataset customers to look up"},
            b"",
        )

        frames = host(read_task(package(LOOKING_UP)), refused, refused, ACK, refused, ACK)

        [first, *_] = decode_block(next(frame for frame in frames if frame.type == "block").body)
        assert "KeyError: 'no dataset customers to look up'" in str(first.invalid)

    def test_a_lookup_answered_with_anything_else_breaks_the_protocol(self, package: WritePackage) -> None:
        with pytest.raises(ProtocolError, match="a lookup was answered with ack"):
            host(read_task(package(LOOKING_UP)), ACK)


class TestTheProtocol:
    def test_a_first_frame_that_is_not_a_task_is_refused(self) -> None:
        with pytest.raises(ProtocolError, match="the host was asked for ack, not a task"):
            host(ACK)

    def test_a_block_answered_with_anything_else_breaks_the_protocol(self, package: WritePackage) -> None:
        with pytest.raises(ProtocolError, match="a block was answered with lookup_result"):
            host(read_task(package(PACKAGE)), {"type": "lookup_result"})

    def test_the_host_serves_tasks_one_after_another(self, package: WritePackage) -> None:
        module = package(PACKAGE)

        frames = without_logs(host(read_task(module), ACK, ACK, read_task(module), ACK, ACK))

        assert [frame.type for frame in frames] == ["block", "block", "end", "block", "block", "end"]


class TestSecrets:
    def test_each_exact_value_is_masked_in_texts_and_records(self) -> None:
        redactor = Redactor(["s3cr3t-value", "s3cr3t", "abc"])

        assert redactor.text("a s3cr3t-value and a s3cr3t, abc") == "a **** and a ****, abc"
        assert redactor.value({"s3cr3t": ["x s3cr3t", ("s3cr3t",)], "n": 5}) == {"****": ["x ****", ["****"]], "n": 5}

    def test_with_no_secrets_a_value_is_left_as_it_is(self) -> None:
        record = {"note": ("a", "b")}

        assert Redactor().value(record) is record

    def test_a_task_gets_only_the_secrets_its_connectors_schema_names(self) -> None:
        schema = {"properties": {"token": {"type": "string", "x-fcon-secret": "shop_token"}, "region": {}}}
        values = {"shop_token": "a", "crm_token": "b"}

        assert secrets_for_task(schema, values) == {"shop_token": "a"}
        assert secrets_for_task(schema, {}) == {}
        assert secrets_for_task(None, values) == {}


class _Answers(BaseHTTPRequestHandler):
    """Answers each path with the status it names: `/status/429`."""

    def do_GET(self) -> None:
        status = int(self.path.rsplit("/", 1)[1])
        self.send_response(status)
        if status == 429:
            self.send_header("Retry-After", "7")
        self.send_header("Link", '</orders?page=2>; rel="next"')
        self.send_header("Link", '</help>; rel="help"')
        self.end_headers()
        self.wfile.write(b"answer")

    def log_message(self, format: str, *args: object) -> None:  # the base class's name
        """Keeps the test's output quiet."""


@pytest.fixture
def web_api() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Answers)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


class TestTheSharedWebClient:
    def test_an_answer_comes_back_and_its_cost_is_counted(self, web_api: str) -> None:
        meter = CallMeter()
        client = WebClient(meter=meter)

        answer = client.request("GET", f"{web_api}/status/200", cost=3)
        client.request("GET", f"{web_api}/status/404")

        assert (answer.status, answer.body) == (200, b"answer")
        assert meter.take() == 4
        assert meter.take() == 0

    def test_a_client_error_that_wont_change_is_returned(self, web_api: str) -> None:
        assert WebClient().request("GET", f"{web_api}/status/404").status == 404

    @pytest.mark.parametrize("status", [200, 404])
    def test_a_header_sent_twice_keeps_both_its_values(self, web_api: str, status: int) -> None:
        answer = WebClient().request("GET", f"{web_api}/status/{status}")

        assert answer.headers["link"] == '</orders?page=2>; rel="next", </help>; rel="help"'

    @pytest.mark.parametrize(
        ("said", "wait"),
        [
            ({"retry-after": " 7 "}, timedelta(seconds=7)),
            ({"retry-after": "Sat, 26 Dec 2026 12:00:00 GMT"}, None),
            ({}, None),
        ],
        ids=["seconds", "a-date", "nothing"],
    )
    def test_an_answer_gives_the_wait_it_asks_for(self, said: dict[str, str], wait: timedelta | None) -> None:
        assert WebAnswer(409, said, b"").retry_after == wait

    @pytest.mark.parametrize("status", [408, 425, 503])
    def test_an_answer_that_may_change_is_a_retry(self, web_api: str, status: int) -> None:
        with pytest.raises(Retry, match=f"GET 127.0.0.1 answered {status}"):
            WebClient().request("GET", f"{web_api}/status/{status}")

    def test_too_many_requests_is_a_retry_after_the_wait_asked_for(self, web_api: str) -> None:
        with pytest.raises(Retry) as retried:
            WebClient().request("GET", f"{web_api}/status/429")

        assert retried.value.after == timedelta(seconds=7)

    def test_a_system_that_cannot_be_reached_is_a_retry(self, free_port: int) -> None:
        with pytest.raises(Retry, match="GET 127.0.0.1 could not be reached"):
            WebClient().request("GET", f"http://127.0.0.1:{free_port}/", timeout_s=2)

    def test_only_http_and_https_are_called(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="only http and https addresses, not file"):
            WebClient().request("GET", (tmp_path / "x").as_uri())

    def test_a_cost_below_zero_is_refused(self, web_api: str) -> None:
        with pytest.raises(ValueError, match="a whole number of 0 or more, not -1"):
            WebClient().request("GET", web_api, cost=-1)


WAREHOUSE = """
import fcon_sdk as fc
from fcon_sdk.testing import MemorySource

class WarehouseSettings(fc.Settings):
    token: fc.Secret = fc.Secret("shop_token")
    region: str = "eu"

class Warehouse(fc.Destination):
    write_mode = "upsert"
    repeat_safe = "search_first"
    settings = WarehouseSettings

    def find(self, ctx, change):
        return fc.Outcome("already_current", dest_id="found-" + change.key) if change.key == "1" else None

    def write(self, ctx, block):
        ctx.log.info("writing %d with %s", len(block.changes), ctx.settings.token.reveal())
        about = f"{block.kind} {block.block_key} {dict(block.partition.values)} {ctx.settings.region}"
        return fc.Outcomes({
            change.change_id: fc.Outcome("applied", dest_id=f"{about} {change.op} {change.record}")
            if change.key != "3" else fc.Outcome("refused", reason="no stock with " + ctx.settings.token.reveal())
            for change in block.changes
        })

    def reverse(self, ctx, block):
        return fc.Outcomes({change.change_id: fc.Outcome("applied", dest_id="undone") for change in block.changes})

orders = fc.Dataset("orders", source=MemorySource([], key="order_id"), key="order_id", change=fc.Full())
flow = fc.Flow("orders-copy", orders, to=[Warehouse("warehouse")])
"""


def failing_destination(raised: str) -> str:
    return f"""
        import fcon_sdk as fc
        from datetime import timedelta
        from fcon_sdk.testing import MemorySource
        class Settings(fc.Settings):
            token: fc.Secret = fc.Secret("shop_token")
            region: str = "eu"
        class Warehouse(fc.Destination):
            write_mode = "upsert"
            repeat_safe = "update_by_key"
            settings = Settings
            def write(self, ctx, block):
                secret = ctx.settings.token.reveal()
                raise {raised}
        orders = fc.Dataset("orders", source=MemorySource([], key="order_id"), key="order_id", change=fc.Full())
        flow = fc.Flow("orders-copy", orders, to=[Warehouse("warehouse")])
    """


CHANGES = [
    Change("1#0", "upsert", "1", {"order_id": 1}, "d-1:0:1", maybe_sent=True),
    Change("2#0", "upsert", "2", {"order_id": 2}, "d-1:0:2", maybe_sent=True),
    Change("3#0", "delete", "3", {"order_id": 3}, "d-1:0:3", {"3#0": "W-3"}),
]

SPLIT_PER_LINE = """
route = flow.route("warehouse")

@route.transform
def per_line(change, ctx):
    if change.op == "delete":
        return change
    note = "for " + ctx.settings.token.reveal()
    return [fc.Change(change.change_id, "upsert", f"{change.key}-{n}", {**change.record, "line": n, "note": note},
                      change.idem_key, change.dest_ids, change.maybe_sent) for n in (1, 2)]
"""

ROUNDED = """
import pyarrow as pa
route = flow.route("warehouse")

@route.transform_table
def rounded(table, ctx):
    return table.append_column("rounded", pa.array([True] * table.num_rows))
"""

SKIPS_TWO = """
route = flow.route("warehouse")

@route.transform
def without_two(change, ctx):
    return fc.Skip if change.key == "2" else change
"""

FAILING_TRANSFORM = """
route = flow.route("warehouse")

@route.transform
def broken(change, ctx):
    raise TypeError("order " + change.key + " cannot be shaped")
"""


def deliver_task(module: str, changes: list[Change] = CHANGES, **changed: object) -> tuple[dict[str, object], bytes]:
    task: dict[str, object] = {
        "type": "deliver",
        "package": "shop-flows",
        "contract": 1,
        "modules": [module],
        "route": "warehouse",
        "settings": {"environment": {"region": "in"}},
        "secrets": {"shop_token": TOKEN},
        "delivery_id": "d-1",
        "block_no": 0,
        "partition": {"values": {"day": "2026-10-18"}, "starts_at": None, "ends_at": None},
        "kind": "changes",
        "block_key": "d-1:0",
        "reverse": False,
    }
    return task | changed, encode_changes(changes)


def keeping_deleted(code: str) -> str:
    """The warehouse's package `code`, its destination one that skips deletes."""
    return code.replace(
        "    settings = WarehouseSettings\n", '    settings = WarehouseSettings\n    deletes = "skip"\n'
    )


def answered(frames: list[Frame]) -> list[CrossingOutcome]:
    (outcomes,) = [frame for frame in frames if frame.type == "outcomes"]
    return decode_outcomes(outcomes.body).outcomes


def skipped(frames: list[Frame]) -> list[str]:
    (outcomes,) = [frame for frame in frames if frame.type == "outcomes"]
    return decode_outcomes(outcomes.body).skipped


class TestADelivery:
    def test_a_maybe_sent_change_found_is_not_written_and_the_rest_are(self, package: WritePackage) -> None:
        outcomes = answered(host(deliver_task(package(WAREHOUSE))))

        assert [(each.change_id, each.status) for each in outcomes] == [
            ("1#0", "already_current"),
            ("2#0", "applied"),
            ("3#0", "refused"),
        ]

    def test_the_destination_gets_the_block_its_slice_and_its_settings(self, package: WritePackage) -> None:
        outcomes = answered(host(deliver_task(package(WAREHOUSE))))

        assert outcomes[1].dest_id == "changes d-1:0 {'day': '2026-10-18'} in upsert {'order_id': 2}"

    def test_a_field_a_change_does_not_have_reaches_the_destination_absent(self, package: WritePackage) -> None:
        changes = [
            Change("4#0", "upsert", "4", {"order_id": 4}, "k4"),
            Change("5#0", "upsert", "5", {"note": "x"}, "k5"),
        ]

        outcomes = answered(host(deliver_task(package(WAREHOUSE), changes)))

        assert [str(each.dest_id).split(" upsert ")[1] for each in outcomes] == ["{'order_id': 4}", "{'note': 'x'}"]

    def test_a_reason_holding_a_secret_crosses_masked(self, package: WritePackage) -> None:
        assert answered(host(deliver_task(package(WAREHOUSE))))[2].reason == "no stock with ****"

    def test_the_destinations_log_lines_reach_the_supervisor_masked(self, package: WritePackage) -> None:
        (log,) = [frame for frame in host(deliver_task(package(WAREHOUSE))) if frame.type == "log"]

        assert (log.header["logger"], log.header["message"]) == ("fcon.flow.warehouse", "writing 2 with ****")

    def test_a_reverse_undoes_the_whole_block(self, package: WritePackage) -> None:
        outcomes = answered(host(deliver_task(package(WAREHOUSE), reverse=True)))

        assert {(each.status, each.dest_id) for each in outcomes} == {("applied", "undone")}

    def test_a_route_transform_shapes_the_pieces_answered(self, package: WritePackage) -> None:
        outcomes = answered(host(deliver_task(package(WAREHOUSE + SPLIT_PER_LINE))))

        assert [(each.change_id, each.op, each.key, each.status) for each in outcomes] == [
            ("1#0", "upsert", "1-1", "applied"),
            ("1#1", "upsert", "1-2", "applied"),
            ("2#0", "upsert", "2-1", "applied"),
            ("2#1", "upsert", "2-2", "applied"),
            ("3#0", "delete", "3", "refused"),
        ]

    def test_each_piece_crosses_with_the_record_sent(self, package: WritePackage) -> None:
        outcomes = answered(host(deliver_task(package(WAREHOUSE + SPLIT_PER_LINE))))

        assert outcomes[1].record == {"order_id": 1, "line": 2, "note": "for ****"}

    def test_a_source_key_the_route_transforms_skipped_is_answered_as_skipped(self, package: WritePackage) -> None:
        assert skipped(host(deliver_task(package(WAREHOUSE + SKIPS_TWO)))) == ["2"]

    def test_a_delete_the_destination_skips_is_named_and_not_sent(self, package: WritePackage) -> None:
        (_, frame) = host(deliver_task(package(keeping_deleted(WAREHOUSE))))

        answer = decode_outcomes(frame.body)
        assert ([each.change_id for each in answer.outcomes], answer.skipped, answer.undeleted) == (
            ["1#0", "2#0"],
            [],
            ["3"],
        )

    @pytest.mark.parametrize("marked", ["ready", "reverse"])
    def test_a_block_sent_as_it_is_keeps_its_deletes(self, package: WritePackage, marked: str) -> None:
        outcomes = answered(host(deliver_task(package(keeping_deleted(WAREHOUSE)), CHANGES, **{marked: True})))

        assert [each.change_id for each in outcomes] == ["1#0", "2#0", "3#0"]

    def test_pieces_marked_ready_are_written_as_they_are(self, package: WritePackage) -> None:
        kept = [Change("2#1", "upsert", "2-B", {"line": 2, "price": Decimal("9.50")}, "the-first-idem-key")]

        (outcome,) = answered(host(deliver_task(package(WAREHOUSE + SPLIT_PER_LINE), kept, ready=True)))

        assert (outcome.change_id, outcome.key, outcome.status) == ("2#1", "2-B", "applied")
        assert "upsert {'line': 2, 'price': Decimal('9.50')}" in str(outcome.dest_id)

    def test_a_ready_piece_an_earlier_try_sent_is_found_not_written_again(self, package: WritePackage) -> None:
        kept = [Change("1#0", "upsert", "1", {"order_id": 1}, "k1", maybe_sent=True)]

        (outcome,) = answered(host(deliver_task(package(WAREHOUSE), kept, ready=True)))

        assert (outcome.status, outcome.dest_id) == ("already_current", "found-1")

    def test_a_slice_left_with_no_records_is_written_as_one_empty_complete_block(self, package: WritePackage) -> None:
        frames = host(deliver_task(package(WAREHOUSE), [], ready=True, kind="complete"))

        assert [frame.header["message"] for frame in frames if frame.type == "log"] == ["writing 0 with ****"]

    def test_a_route_table_transform_shapes_the_upserts_by_the_datasets_key(self, package: WritePackage) -> None:
        outcomes = answered(host(deliver_task(package(WAREHOUSE + ROUNDED))))

        assert [each.record for each in outcomes] == [
            {"order_id": 1, "rounded": True},
            {"order_id": 2, "rounded": True},
            {"order_id": 3},
        ]

    def test_a_reverse_sends_the_pieces_as_given_never_transformed(self, package: WritePackage) -> None:
        outcomes = answered(host(deliver_task(package(WAREHOUSE + SPLIT_PER_LINE), reverse=True)))

        assert [(each.change_id, each.key) for each in outcomes] == [("1#0", "1"), ("2#0", "2"), ("3#0", "3")]

    def test_a_block_whose_time_to_send_ran_out_sends_nothing_and_is_tried_again(self, package: WritePackage) -> None:
        frames = host(deliver_task(package(WAREHOUSE), send_by=time.monotonic()))

        end = ending(frames)
        assert (end["outcome"], end["reason"]) == ("passing", TOO_LATE)
        assert not [frame for frame in frames if frame.type == "log"]  # the destination wrote nothing

    def test_a_block_with_time_left_to_send_goes(self, package: WritePackage) -> None:
        assert len(answered(host(deliver_task(package(WAREHOUSE), send_by=time.monotonic() + 30)))) == 3

    def test_a_route_transforms_error_is_lasting(self, package: WritePackage) -> None:
        end = ending(host(deliver_task(package(WAREHOUSE + FAILING_TRANSFORM))))

        assert end["outcome"] == "lasting"
        assert "TypeError: order 1 cannot be shaped" in str(end["reason"])

    def test_a_route_transforms_error_is_logged_by_its_kind_never_its_key(self, package: WritePackage) -> None:
        (log,) = [frame for frame in host(deliver_task(package(WAREHOUSE + FAILING_TRANSFORM))) if frame.type == "log"]

        assert (log.header["logger"], log.header["message"]) == (
            "fcon.flow.warehouse",
            "a route transform failed with TypeError",
        )

    def test_the_host_delivers_blocks_one_after_another(self, package: WritePackage) -> None:
        module = package(WAREHOUSE)

        frames = without_logs(host(deliver_task(module), deliver_task(module, block_no=1)))

        assert [frame.type for frame in frames] == ["outcomes", "outcomes"]

    def test_a_route_the_package_does_not_declare_is_lasting(self, package: WritePackage) -> None:
        end = ending(host(deliver_task(package(WAREHOUSE), route="archive")))

        assert end["reason"] == (
            "route-not-declared: shop-flows: the package declares no route archive. "
            "Install the package version that declares it."
        )

    def test_changes_the_hub_never_sends_break_the_protocol(self, package: WritePackage) -> None:
        task, _ = deliver_task(package(WAREHOUSE))

        with pytest.raises(ProtocolError, match="the block is not Arrow IPC"):
            host((task, b"not arrow"))


class TestHowADeliveryEnds:
    def test_retry_is_passing_with_its_wait(self, package: WritePackage) -> None:
        module = package(failing_destination('fc.Retry(timedelta(seconds=90), "busy with " + secret)'))

        assert ending(host(deliver_task(module))) == {
            "type": "end",
            "outcome": "passing",
            "reason": "busy with ****",
            "retry_after_s": 90.0,
            "calls": 0,
        }

    def test_a_bare_retry_says_the_destination_asked_to_try_again(self, package: WritePackage) -> None:
        end = ending(host(deliver_task(package(failing_destination("fc.Retry()")))))

        assert end["reason"] == "the destination asked to try again"

    def test_an_answer_leaving_a_change_out_is_passing(self, package: WritePackage) -> None:
        module = package(failing_destination("fc.Retry()").replace("raise fc.Retry()", "return fc.Outcomes()"))

        end = ending(host(deliver_task(module)))

        assert (end["outcome"], end["reason"]) == (
            "passing",
            "the destination gave no outcome for 3 change(s), the first 1#0",
        )

    def test_fail_is_lasting(self, package: WritePackage) -> None:
        end = ending(host(deliver_task(package(failing_destination('fc.Fail("the warehouse is closed")')))))

        assert end == {"type": "end", "outcome": "lasting", "reason": "the warehouse is closed", "calls": 0}

    def test_a_programming_error_is_lasting(self, package: WritePackage) -> None:
        end = ending(host(deliver_task(package(failing_destination('KeyError("sku near " + secret)')))))

        assert end["outcome"] == "lasting"
        assert "KeyError: 'sku near ****'" in str(end["reason"])

    def test_an_unclassified_error_is_passing(self, package: WritePackage) -> None:
        end = ending(host(deliver_task(package(failing_destination('ConnectionError("refused for " + secret)')))))

        assert end["outcome"] == "passing"
        assert "ConnectionError: refused for ****" in str(end["reason"])

    def test_running_out_of_memory_is_reported_as_a_crash(self, package: WritePackage) -> None:
        incoming, outgoing = io.BytesIO(), io.BytesIO()
        task, body = deliver_task(package(failing_destination("MemoryError()")))
        write_frame(incoming, task, body)
        incoming.seek(0)

        with pytest.raises(SystemExit):
            serve(incoming, outgoing)

        outgoing.seek(0)
        assert read_frame(outgoing) == Frame({"type": "crash", "kind": "out_of_memory"})


class TestABrokenWireEndsTheHost:
    """A broken wire is never answered with an `end` frame, which would put the stream out of step."""

    def test_in_a_delivery(self, package: WritePackage) -> None:
        module = package(
            failing_destination("fc.Retry()").replace(
                "raise fc.Retry()", 'ctx.lookup("customers").get("c1")  # asks the supervisor, who has gone'
            )
        )

        with pytest.raises(ProtocolError, match="the supervisor closed the wire"):
            host(deliver_task(module))

    def test_in_a_read_whose_source_catches_every_error(self, package: WritePackage) -> None:
        module = package("""
            import fcon_sdk as fc
            class Shop(fc.Source):
                def read(self, ctx, pos, partition=None):
                    try:
                        ctx.lookup("customers").get("c1")
                    except Exception:
                        pass
                    yield fc.Block([], last=True)
            orders = fc.Dataset("orders", source=Shop(), key="order_id", change=fc.Full())
        """)

        with pytest.raises(ProtocolError, match="the supervisor closed the wire"):
            host(read_task(module))


ERP = """
import fcon_sdk as fc
from fcon_sdk.testing import MemorySource

class ErpSettings(fc.Settings):
    base_address: str = "https://erp.example.test/api"
    client_id: str
    key: fc.Secret = fc.Secret("erp-api-key")

class Prices(fc.Source):
    connection = "erp-prices"
    settings = ErpSettings

    def read(self, ctx, pos, partition=None):
        yield fc.Block(last=True)

    def test(self, ctx):
        ctx.log.info("signing in to %s as %s", ctx.settings.base_address, ctx.settings.client_id)
        if ctx.settings.key.reveal() != "the-accepted-key":
            raise fc.Fail("the ERP refused the key " + ctx.settings.key.reveal())

class Untested(fc.Destination):
    write_mode = "upsert"
    repeat_safe = "update_by_key"
    connection = "erp-prices"

    def write(self, ctx, block):
        return fc.Outcomes.all_applied(block)

class Stores(fc.Destination):
    write_mode = "upsert"
    repeat_safe = "update_by_key"
    settings = ErpSettings

    def write(self, ctx, block):
        return fc.Outcomes.all_applied(block)

    def test(self, ctx):
        raise KeyError(ctx.settings.key.reveal())

prices = fc.Dataset("prices", source=Prices(), key="sku", change=fc.Full())
flow = fc.Flow("prices-copy", prices, to=[Untested("archive"), Stores("stores")])
"""


def connection_test_task(module: str, **changes: object) -> dict[str, object]:
    task: dict[str, object] = {
        "type": "test",
        "package": "shop-flows",
        "contract": 1,
        "modules": [module],
        "kind": "dataset",
        "name": "prices",
        "settings": {"environment": {"client_id": "hub"}},
        "secrets": {"erp-api-key": "the-accepted-key"},
    }
    return task | changes


class TestATest:
    def test_a_connector_whose_test_returns_is_ok(self, package: WritePackage) -> None:
        assert ending(host(connection_test_task(package(ERP)))) == {"type": "end", "outcome": "ok"}

    def test_the_connectors_test_gets_its_settings_in_force(self, package: WritePackage) -> None:
        (log,) = [frame for frame in host(connection_test_task(package(ERP))) if frame.type == "log"]

        assert log.header["message"] == "signing in to https://erp.example.test/api as hub"

    def test_a_test_that_raises_fail_is_failed_with_its_reason_masked(self, package: WritePackage) -> None:
        end = ending(host(connection_test_task(package(ERP), secrets={"erp-api-key": "a-wrong-key"})))

        assert end == {"type": "end", "outcome": "failed", "reason": "the ERP refused the key ****"}

    def test_any_other_error_is_failed_naming_its_kind_masked(self, package: WritePackage) -> None:
        end = ending(host(connection_test_task(package(ERP), kind="route", name="stores")))

        assert end == {"type": "end", "outcome": "failed", "reason": "KeyError: '****'"}

    def test_a_connector_without_a_test_says_so(self, package: WritePackage) -> None:
        assert ending(host(connection_test_task(package(ERP), kind="route", name="archive"))) == {
            "type": "end",
            "outcome": "no_test",
        }

    def test_a_setting_without_a_value_is_failed_saying_which(self, package: WritePackage) -> None:
        end = ending(host(connection_test_task(package(ERP), settings={})))

        assert end["outcome"] == "failed"
        assert str(end["reason"]).startswith("setting-without-value: ErpSettings.client_id: client_id has no value")

    def test_a_secret_without_a_value_is_failed_saying_which(self, package: WritePackage) -> None:
        end = ending(host(connection_test_task(package(ERP), secrets={})))

        assert str(end["reason"]).startswith("secret-without-value: ErpSettings.key: the secret erp-api-key")

    def test_an_entry_the_package_does_not_declare_is_failed(self, package: WritePackage) -> None:
        end = ending(host(connection_test_task(package(ERP), kind="route", name="invoices")))

        assert end["reason"] == (
            "route-not-declared: shop-flows: the package declares no route invoices. "
            "Install the package version that declares it."
        )

    def test_a_kind_that_is_neither_a_dataset_nor_a_route_breaks_the_protocol(self, package: WritePackage) -> None:
        with pytest.raises(ProtocolError, match="a test of a flow"):
            host(connection_test_task(package(ERP), kind="flow"))
