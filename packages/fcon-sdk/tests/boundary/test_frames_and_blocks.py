"""What crosses between a package host and its supervisor: frames, and blocks of records inside them (host-boundary tasks 1.1 to 1.4).

A frame is a JSON header and an optional body, each length-prefixed and capped before it is read
(design decision 1); a crossing block is Arrow IPC, each record beside its source key and the
host's shape-check reasons (decision 4).
"""

# pyarrow ships no type information; the tests build Arrow tables and streams with it.
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false

import io
import struct
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pyarrow as pa
import pytest

import fcon_sdk as fc
from fcon_sdk.boundary.blocks import CrossingRecord, decode_block, encode_block
from fcon_sdk.boundary.frames import HEADER_CAP, Frame, ProtocolError, read_frame, write_frame


def framed(header: bytes, body: bytes = b"") -> io.BytesIO:
    return io.BytesIO(struct.pack(">I", len(header)) + header + struct.pack(">I", len(body)) + body)


class TestFrames:
    def test_a_frame_comes_back_as_it_was_written(self) -> None:
        stream = io.BytesIO()
        write_frame(stream, {"type": "block", "cursor": {"at": "2026-10-18"}, "last": False}, b"\x01\x02")
        write_frame(stream, {"type": "ack", "cancel": True})
        stream.seek(0)

        assert read_frame(stream) == Frame(
            {"type": "block", "cursor": {"at": "2026-10-18"}, "last": False}, b"\x01\x02"
        )
        assert read_frame(stream) == Frame({"type": "ack", "cancel": True})
        assert read_frame(stream) is None

    def test_a_frame_says_its_type(self) -> None:
        assert Frame({"type": "end", "outcome": "done"}).type == "end"

    def test_a_header_over_its_cap_is_refused_before_it_is_read(self) -> None:
        stream = io.BytesIO(struct.pack(">I", HEADER_CAP + 1))

        with pytest.raises(ProtocolError, match="header of 65537 bytes is over the cap of 65536"):
            read_frame(stream)

    def test_a_body_over_its_cap_is_refused_before_it_is_read(self) -> None:
        header = b'{"type":"block"}'
        stream = io.BytesIO(struct.pack(">I", len(header)) + header + struct.pack(">I", 1001))

        with pytest.raises(ProtocolError, match="body of 1001 bytes is over the cap of 1000"):
            read_frame(stream, body_cap=1000)

    def test_a_stream_that_ends_inside_a_frame_is_refused(self) -> None:
        with pytest.raises(ProtocolError, match="the stream ended inside a frame"):
            read_frame(io.BytesIO(struct.pack(">I", 10) + b"{}"))

    @pytest.mark.parametrize("header", [b"not json", b"[1, 2]", b'{"kind": "block"}', b'{"type": 7}', b"\xff\xfe"])
    def test_a_header_that_is_not_an_object_with_a_type_is_refused(self, header: bytes) -> None:
        with pytest.raises(ProtocolError, match="a frame's header must be a JSON object with a type"):
            read_frame(framed(header))

    @pytest.mark.parametrize("header", [b"[" * 60_000, b'{"type": "end", "retry_after_s": NaN}'])
    def test_a_header_too_deep_or_with_a_number_json_has_not_is_refused(self, header: bytes) -> None:
        with pytest.raises(ProtocolError, match="a frame's header must be a JSON object with a type"):
            read_frame(framed(header))

    def test_writing_a_header_over_its_cap_is_refused(self) -> None:
        with pytest.raises(ProtocolError, match="over the cap"):
            write_frame(io.BytesIO(), {"type": "log", "message": "x" * HEADER_CAP})

    def test_writing_a_body_over_its_cap_is_refused(self) -> None:
        with pytest.raises(ProtocolError, match="body of 11 bytes is over the cap of 10"):
            write_frame(io.BytesIO(), {"type": "block"}, b"x" * 11, body_cap=10)


ORDER = {
    "order_id": 1001,
    "amount": Decimal("12.00"),
    "ordered_at": datetime(2026, 10, 18, 9, 30, tzinfo=UTC),
    "day": date(2026, 10, 18),
    "lines": [{"sku": "A-1", "qty": 2}],
    "note": None,
}


class TestCrossingBlocks:
    def test_records_cross_with_their_source_keys_and_reasons_unchanged(self) -> None:
        records = [
            CrossingRecord("1001", ORDER),
            CrossingRecord("1002", {**ORDER, "order_id": 1002, "amount": "twelve"}, "amount is a text, not a decimal"),
        ]

        assert decode_block(encode_block(records)) == records

    def test_a_record_keeps_the_key_it_was_read_with_beside_a_transformed_one(self) -> None:
        records = [CrossingRecord("1001", {**ORDER, "order_id": 9999})]

        (back,) = decode_block(encode_block(records))

        assert (back.source_key, back.record["order_id"]) == ("1001", 9999)

    @pytest.mark.parametrize("number", [2**63, -(2**63) - 1, 123456789012345678901], ids=["above", "below", "far"])
    def test_a_whole_number_past_64_bits_crosses_exactly(self, number: int) -> None:
        records = [CrossingRecord("1001", {"reference": 7}), CrossingRecord("1002", {"reference": number})]

        assert decode_block(encode_block(records)) == records

    @pytest.mark.parametrize("number", ["1" * 77, "0." + "1" * 77, "1E+80"], ids=["digits", "places", "exponent"])
    def test_a_decimal_past_what_a_typed_column_holds_crosses_exactly(self, number: str) -> None:
        records = [
            CrossingRecord("1001", {"amount": Decimal(number)}),
            CrossingRecord("1002", {"amount": Decimal(number)}),
        ]

        assert decode_block(encode_block(records)) == records

    def test_no_records_make_an_empty_body(self) -> None:
        assert encode_block([]) == b""
        assert decode_block(b"") == []

    def test_a_field_named_like_the_hubs_columns_is_refused(self) -> None:
        with pytest.raises(ValueError, match="may not start with _fcon_: _fcon_source_key"):
            encode_block([CrossingRecord("1", {"_fcon_source_key": "2"})])

    def test_a_body_that_is_not_arrow_is_refused(self) -> None:
        with pytest.raises(ProtocolError, match="the block is not Arrow IPC"):
            decode_block(b"not arrow at all")

    def test_a_block_without_the_hubs_columns_is_refused(self) -> None:
        sink = pa.BufferOutputStream()
        table = pa.table({"order_id": [1]})
        with pa.ipc.new_stream(sink, table.schema) as writer:
            writer.write_table(table)

        with pytest.raises(ProtocolError, match="the block has no _fcon_source_key column of texts"):
            decode_block(sink.getvalue().to_pybytes())

    def test_a_column_of_a_type_the_hub_never_writes_is_refused_before_its_rows_are_read(self) -> None:
        table = pa.table(
            {"x": pa.nulls(3), "_fcon_source_key": ["1", "2", "3"], "_fcon_invalid": pa.nulls(3, pa.string())}
        )

        with pytest.raises(ProtocolError, match="the block's column x is null, a type the hub never sends"):
            decode_block(arrow_stream(table))

    def test_a_block_larger_than_its_cap_once_read_is_refused(self) -> None:
        body = encode_block([CrossingRecord(str(n), {"note": "x" * 100}) for n in range(100)])

        with pytest.raises(ProtocolError, match="the block holds more than 5000 bytes once read"):
            decode_block(body, cap=5_000)

    def test_a_json_column_that_does_not_read_back_is_refused(self) -> None:
        field = pa.field("lines", pa.string(), metadata={b"fcon.json": b"1"})
        table = pa.Table.from_arrays(
            [pa.array(["{not json"]), pa.array(["1"]), pa.array([None], pa.string())],
            schema=pa.schema(
                [field, pa.field("_fcon_source_key", pa.string()), pa.field("_fcon_invalid", pa.string())]
            ),
        )

        with pytest.raises(ProtocolError, match="the block's column lines does not read back"):
            decode_block(arrow_stream(table))


def hub_columns(rows: int, keys: Any = None) -> dict[str, Any]:
    return {
        "_fcon_source_key": pa.array(keys if keys is not None else [str(n) for n in range(rows)], pa.string()),
        "_fcon_invalid": pa.nulls(rows, pa.string()),
    }


class TestHostileBlocks:
    """Blocks no host writes, which a hostile package could send: each is a protocol break, never a raw error."""

    @pytest.mark.parametrize(
        ("columns", "reason"),
        [
            ({"_fcon_person": pa.array(["p"])}, "the block's column _fcon_person is the hub's own"),
            ({"at": pa.array([2**62], pa.timestamp("us"))}, "the block's values do not read back"),
            ({"day": pa.array([2**30], pa.date32())}, "the block's values do not read back"),
        ],
    )
    def test_a_column_that_cannot_be_the_hubs_or_read_back_is_refused(
        self, columns: dict[str, Any], reason: str
    ) -> None:
        with pytest.raises(ProtocolError, match=reason):
            decode_block(arrow_stream(pa.table(columns | hub_columns(1))))

    def test_a_record_without_its_source_key_is_refused(self) -> None:
        with pytest.raises(ProtocolError, match="a record crossed without its source key"):
            decode_block(arrow_stream(pa.table({"order_id": [1]} | hub_columns(1, [None]))))

    def test_a_block_naming_the_source_key_twice_is_refused(self) -> None:
        keys = pa.array(["1"], pa.string())
        table = pa.Table.from_arrays(
            [keys, keys, pa.nulls(1, pa.string())],
            names=["_fcon_source_key", "_fcon_source_key", "_fcon_invalid"],
        )

        with pytest.raises(ProtocolError, match="the block has no _fcon_source_key column of texts"):
            decode_block(arrow_stream(table))

    def test_a_json_value_that_does_not_read_back_as_a_decimal_is_refused(self) -> None:
        field = pa.field("amount", pa.string(), metadata={b"fcon.json": b"1"})
        table = pa.Table.from_arrays(
            [pa.array(['{"$decimal": "zz"}']), *hub_columns(1).values()],
            schema=pa.schema(
                [field, pa.field("_fcon_source_key", pa.string()), pa.field("_fcon_invalid", pa.string())]
            ),
        )

        with pytest.raises(ProtocolError, match="the block's column amount does not read back"):
            decode_block(arrow_stream(table))


def arrow_stream(table: Any) -> bytes:
    sink = pa.BufferOutputStream()
    with pa.ipc.new_stream(sink, table.schema) as writer:
        writer.write_table(table)
    return sink.getvalue().to_pybytes()


class TestBlocksFromArrowTables:
    def test_a_source_may_yield_an_arrow_table(self) -> None:
        block = fc.Block(pa.table({"order_id": [1001, 1002], "shop": ["north", "south"]}), cursor=2, last=True)

        assert block.records == ({"order_id": 1001, "shop": "north"}, {"order_id": 1002, "shop": "south"})
