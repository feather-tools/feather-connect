"""What crosses for a deliver task (engine-tasks, decision 7): a block's changes to the host, its outcomes back.

The changes are one Arrow stream: each change's fields as columns, beside the hub's columns for
its id, operation, key, idempotency key, known pieces and maybe-sent mark. The outcomes are an
Arrow stream of change id, status, destination id and reason. Both are validated fully when read.
"""

# pyarrow ships no type information; the tests build Arrow tables and streams with it.
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pyarrow as pa
import pytest

from fcon_sdk.boundary.delivering import (
    BlockAnswer,
    CrossingOutcome,
    decode_changes,
    decode_outcomes,
    encode_changes,
    encode_outcomes,
)
from fcon_sdk.boundary.frames import ProtocolError
from fcon_sdk.changes import Change, Outcome, Outcomes

UPSERT = Change(
    "1001",
    "upsert",
    "1001",
    {"order_id": 1001, "amount": Decimal("12.00"), "at": datetime(2026, 10, 18, 9, 30, tzinfo=UTC), "lines": [1]},
    "d-1:0:1001",
    {"1001": "W-1001", "1001#1": None},
    True,
)
DELETE = Change("1002", "delete", "1002", None, "d-1:0:1002")
LAST_CONTENT = Change("1003#0", "delete", "1003", {"order_id": 1003, "total": 5}, "d-1:0:1003", {"1003#0": "W-1003"})


def arrow_stream(table: Any) -> bytes:
    sink = pa.BufferOutputStream()
    with pa.ipc.new_stream(sink, table.schema) as writer:
        writer.write_table(table)
    return sink.getvalue().to_pybytes()


def hub(**changed: Any) -> dict[str, Any]:
    """The hub's columns of one upsert, with `changed` in place of some."""
    columns: dict[str, Any] = {
        "_fcon_change_id": pa.array(["1"], pa.string()),
        "_fcon_op": pa.array(["upsert"], pa.string()),
        "_fcon_key": pa.array(["1"], pa.string()),
        "_fcon_idem": pa.array(["d:0:1"], pa.string()),
        "_fcon_known": pa.array(["{}"], pa.string()),
        "_fcon_maybe_sent": pa.array([False], pa.bool_()),
        "_fcon_absent": pa.array(["[]"], pa.string()),
    }
    return columns | changed


class TestChangesCrossing:
    def test_changes_cross_with_their_hub_fields_unchanged(self) -> None:
        assert decode_changes(encode_changes([UPSERT, DELETE])) == [UPSERT, DELETE]

    def test_a_delete_crosses_with_the_keys_last_stored_content(self) -> None:
        (crossed,) = decode_changes(encode_changes([LAST_CONTENT]))

        assert crossed.record == {"order_id": 1003, "total": 5}

    def test_a_field_a_change_does_not_have_stays_absent(self) -> None:
        priced = Change("1#0", "upsert", "1", {"sku": "A-1", "price": Decimal("9.50"), "note": None}, "k1")
        unpriced = Change("2#0", "upsert", "2", {"sku": "A-2"}, "k2")

        assert decode_changes(encode_changes([priced, unpriced])) == [priced, unpriced]

    def test_a_float_stays_a_float_beside_other_types_and_inside_a_value(self) -> None:
        changes = [Change("1#0", "upsert", "1", {"rate": 0.5, "sizes": {"width": 1.5, "price": Decimal("9.50")}}, "k1")]
        changes.append(Change("2#0", "upsert", "2", {"rate": Decimal("0.50")}, "k2"))

        first, second = (change.record or {} for change in decode_changes(encode_changes(changes)))

        assert (repr(first["rate"]), repr(second["rate"])) == ("0.5", "Decimal('0.50')")
        assert repr(first["sizes"]) == "{'price': Decimal('9.50'), 'width': 1.5}"

    @pytest.mark.parametrize("record", [None, {}, {"note": None}], ids=["none", "no-fields", "only-nothing"])
    def test_a_delete_keeps_the_content_it_was_given(self, record: dict[str, object] | None) -> None:
        delete = Change("2#0", "delete", "2", record, "k2")

        assert decode_changes(encode_changes([LAST_CONTENT, delete])) == [LAST_CONTENT, delete]

    @pytest.mark.parametrize(
        ("absent", "reason"),
        [
            ("{no", "a record's absent fields are not a list of names"),
            ('{"price": 1}', "a record's absent fields are not a list of names"),
            ("[1]", "a record's absent fields are not a list of names"),
            ('["stock"]', "a record's absent field is not one of the block's"),
            ('["price"]', "a record has a value in a field it does not have"),
            (None, "a record has a value in a field it does not have"),
        ],
        ids=["not-json", "not-a-list", "not-names", "unknown", "with-a-value", "no-record-with-a-value"],
    )
    def test_absent_fields_that_do_not_fit_the_record_are_refused(self, absent: str | None, reason: str) -> None:
        columns = hub(_fcon_absent=pa.array([absent], pa.string()), price=pa.array([950]))

        with pytest.raises(ProtocolError, match=reason):
            decode_changes(arrow_stream(pa.table(columns)))

    def test_no_changes_make_an_empty_body(self) -> None:
        assert encode_changes([]) == b""
        assert decode_changes(b"") == []

    def test_a_field_named_like_the_hubs_columns_is_refused(self) -> None:
        with pytest.raises(ValueError, match="may not start with _fcon_: _fcon_op"):
            encode_changes([Change("1", "upsert", "1", {"_fcon_op": "x"}, "k")])

    def test_a_body_that_is_not_arrow_is_refused(self) -> None:
        with pytest.raises(ProtocolError, match="the block is not Arrow IPC"):
            decode_changes(b"not arrow")

    def test_a_block_without_a_hub_column_is_refused(self) -> None:
        columns = hub()
        del columns["_fcon_maybe_sent"]

        with pytest.raises(ProtocolError, match="the block has no _fcon_maybe_sent column of true or false"):
            decode_changes(arrow_stream(pa.table(columns)))

    @pytest.mark.parametrize(
        ("changed", "reason"),
        [
            ({"_fcon_op": pa.array(["merge"], pa.string())}, "a change's operation is merge"),
            ({"_fcon_change_id": pa.array([None], pa.string())}, "a change crossed without its _fcon_change_id"),
            ({"_fcon_maybe_sent": pa.array([None], pa.bool_())}, "a change crossed without its _fcon_maybe_sent"),
            ({"_fcon_known": pa.array(["[1]"], pa.string())}, "a change's known pieces are not ids by change"),
            ({"_fcon_known": pa.array(['{"a": 1}'], pa.string())}, "a change's known pieces are not ids by change"),
            ({"_fcon_known": pa.array(["{no"], pa.string())}, "a change's known pieces are not ids by change"),
        ],
        ids=["operation", "change-id", "maybe-sent", "known-list", "known-number", "known-not-json"],
    )
    def test_a_change_the_hub_never_sends_is_refused(self, changed: dict[str, Any], reason: str) -> None:
        with pytest.raises(ProtocolError, match=reason):
            decode_changes(arrow_stream(pa.table(hub(**changed))))


def outcome_columns(**changed: Any) -> dict[str, Any]:
    columns: dict[str, Any] = {
        "change_id": pa.array(["1#0"], pa.string()),
        "status": pa.array(["applied"], pa.string()),
        "dest_id": pa.array([None], pa.string()),
        "reason": pa.array([None], pa.string()),
        "op": pa.array(["upsert"], pa.string()),
        "key": pa.array(["1"], pa.string()),
        "record": pa.array(['{"order_id": 1}'], pa.string()),
        "skipped_key": pa.array([None], pa.string()),
        "undeleted_key": pa.array([None], pa.string()),
    }
    return columns | changed


LINE = Change("1001#1", "upsert", "1001-2", {"sku": "A-7", "at": datetime(2026, 10, 18, tzinfo=UTC)}, "d-1:0:x")


class TestOutcomesCrossing:
    def test_each_piece_crosses_with_its_outcome(self) -> None:
        outcomes = Outcomes({"1001#1": Outcome("applied", dest_id="W-1"), "1002": Outcome("refused", reason="gone")})

        assert decode_outcomes(encode_outcomes([LINE, DELETE], outcomes)).outcomes == [
            CrossingOutcome(
                "1001#1", "applied", "W-1", None, "upsert", "1001-2", {"sku": "A-7", "at": "2026-10-18 00:00:00+00:00"}
            ),
            CrossingOutcome("1002", "refused", None, "gone", "delete", "1002", None),
        ]

    def test_no_outcomes_read_back_as_none(self) -> None:
        assert decode_outcomes(encode_outcomes([], Outcomes())) == BlockAnswer([], [])

    def test_a_source_key_the_transforms_skipped_crosses_beside_the_pieces(self) -> None:
        outcomes = Outcomes({"1001#1": Outcome("applied", dest_id="W-1")})

        assert decode_outcomes(encode_outcomes([LINE], outcomes, skipped=["1003"])).skipped == ["1003"]

    def test_a_source_key_whose_delete_the_destination_skips_crosses_apart_from_the_skipped(self) -> None:
        answer = decode_outcomes(encode_outcomes([], Outcomes(), skipped=["1003"], undeleted=["1004"]))

        assert (answer.skipped, answer.undeleted) == (["1003"], ["1004"])

    def test_a_key_said_both_skipped_and_not_deleted_is_refused(self) -> None:
        nothing = {name: pa.array([None], pa.string()) for name in outcome_columns()}
        columns = nothing | {name: pa.array(["1"], pa.string()) for name in ("skipped_key", "undeleted_key")}

        with pytest.raises(ProtocolError, match="a source key crossed as skipped and as not deleted"):
            decode_outcomes(arrow_stream(pa.table(columns)))

    def test_a_skipped_key_crossing_with_a_piece_is_refused(self) -> None:
        with pytest.raises(ProtocolError, match="a skipped key crossed with a piece"):
            decode_outcomes(arrow_stream(pa.table(outcome_columns(skipped_key=pa.array(["1"], pa.string())))))

    def test_a_column_no_host_writes_is_refused(self) -> None:
        with pytest.raises(ProtocolError, match="the outcomes' column answer is not one a host writes"):
            decode_outcomes(arrow_stream(pa.table(outcome_columns(answer=pa.array(["x"])))))

    def test_outcomes_without_a_column_are_refused(self) -> None:
        columns = outcome_columns()
        del columns["status"]

        with pytest.raises(ProtocolError, match="the block has no status column of texts"):
            decode_outcomes(arrow_stream(pa.table(columns)))

    @pytest.mark.parametrize("column", ["change_id", "status", "op", "key"])
    def test_an_outcome_without_its_piece_or_status_is_refused(self, column: str) -> None:
        with pytest.raises(ProtocolError, match=f"an outcome crossed without its {column}"):
            decode_outcomes(arrow_stream(pa.table(outcome_columns(**{column: pa.array([None], pa.string())}))))

    @pytest.mark.parametrize(
        ("changed", "reason"),
        [
            ({"op": pa.array(["merge"], pa.string())}, "a piece's operation is merge"),
            ({"record": pa.array(["[1]"], pa.string())}, "a piece's record is not an object"),
            ({"record": pa.array(["{no"], pa.string())}, "a piece's record is not an object"),
        ],
        ids=["operation", "record-list", "record-not-json"],
    )
    def test_a_piece_no_host_sends_is_refused(self, changed: dict[str, Any], reason: str) -> None:
        with pytest.raises(ProtocolError, match=reason):
            decode_outcomes(arrow_stream(pa.table(outcome_columns(**changed))))
