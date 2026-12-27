"""What crosses for the approval gate (approval-gate, decisions 1 and 6): a block shaped, and what the destination has now.

A shaped block's pieces come back as they would be written, with every value's type, each field a
piece lacks still absent, and the source keys that were sent nothing named by why. The other side
may run a package's code, so what comes back is checked in full.
"""

# pyarrow ships no type information; the tests build Arrow tables and streams with it.
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pyarrow as pa
import pytest

from fcon_sdk.boundary.blocks import arrow_stream
from fcon_sdk.boundary.frames import ProtocolError
from fcon_sdk.boundary.judging import ShapedBlock, decode_current, decode_shaped, encode_current, encode_shaped
from fcon_sdk.changes import Change

FIRST_LINE = Change(
    "1001#0",
    "upsert",
    "1001-A",
    {"sku": "A-7", "price": Decimal("12.00"), "from": date(2026, 12, 24), "tags": ["new", 1], "note": None},
    "idem-0",
    {"1001#0": "W-1"},
    maybe_sent=True,
)
SECOND_LINE = Change(
    "1001#1", "upsert", "1001-B", {"sku": "B-2", "price": 5, "at": datetime(2026, 1, 1, tzinfo=UTC)}, "i1"
)
DELETE = Change("1002#0", "delete", "1002", None, "idem-2", {"1002#0": None})


def stream(**columns: Any) -> bytes:
    """An Arrow stream of these columns: each one's values, given as a list of texts or an array."""
    arrays = {
        name: pa.array(value, pa.string()) if isinstance(value, list) else value for name, value in columns.items()
    }
    return arrow_stream([pa.field(name, array.type) for name, array in arrays.items()], list(arrays.values()))


def shaped_columns(**changed: Any) -> dict[str, Any]:
    """The columns of a shaped block of one piece, with `changed` in place of some."""
    columns: dict[str, Any] = {
        "_fcon_change_id": ["1#0"],
        "_fcon_op": ["upsert"],
        "_fcon_key": ["1"],
        "_fcon_idem": ["idem"],
        "_fcon_known": ["{}"],
        "_fcon_maybe_sent": pa.array([False], pa.bool_()),
        "_fcon_absent": ["[]"],
        "_fcon_skipped_key": [None],
        "_fcon_undeleted_key": [None],
        "_fcon_preconditions": ["[]"],
    }
    return columns | changed


class TestAShapedBlockCrossing:
    def test_the_pieces_cross_as_they_would_be_written(self) -> None:
        shaped = ShapedBlock((FIRST_LINE, SECOND_LINE, DELETE))

        assert decode_shaped(encode_shaped(shaped)) == shaped

    def test_a_decimal_keeps_its_places_beside_another_type(self) -> None:
        piece, _ = decode_shaped(encode_shaped(ShapedBlock((FIRST_LINE, SECOND_LINE)))).pieces

        assert str((piece.record or {})["price"]) == "12.00"

    @pytest.mark.parametrize("pieces", [(), (FIRST_LINE,)], ids=["alone", "beside-a-piece"])
    def test_the_source_keys_sent_nothing_cross_by_why(self, pieces: tuple[Change, ...]) -> None:
        shaped = ShapedBlock(pieces, skipped=("1003", "1004"), undeleted=("1005",))

        assert decode_shaped(encode_shaped(shaped)) == shaped

    def test_the_preconditions_that_hold_a_piece_cross_beside_it(self) -> None:
        held = {"1001#1": frozenset({"clearance-items", "big-orders"})}
        shaped = ShapedBlock((FIRST_LINE, SECOND_LINE), skipped=("1003",), preconditions=held)

        assert decode_shaped(encode_shaped(shaped)) == shaped

    def test_nothing_at_all_crosses(self) -> None:
        assert decode_shaped(encode_shaped(ShapedBlock(()))) == ShapedBlock(())

    def test_the_pieces_are_left_out_when_it_is_printed(self) -> None:
        assert "A-7" not in repr(ShapedBlock((FIRST_LINE,)))

    @pytest.mark.parametrize(
        ("changed", "reason"),
        [
            ({"_fcon_op": ["merge"]}, "a change's operation is merge"),
            ({"_fcon_skipped_key": ["1"]}, "a skipped key crossed with a piece"),
            ({"_fcon_absent": ['["price"]']}, "a record's absent field is not one of the block's"),
            ({"_fcon_extra": ["x"]}, "the block's column _fcon_extra is the hub's own"),
            ({"_fcon_preconditions": ["[1]"]}, "a piece's preconditions are not a list of names"),
            ({"_fcon_preconditions": [None]}, "a piece crossed without its _fcon_preconditions"),
        ],
        ids=[
            "operation",
            "skipped-with-a-piece",
            "absent-unknown",
            "another-column",
            "preconditions-not-names",
            "no-preconditions",
        ],
    )
    def test_a_piece_no_host_sends_is_refused(self, changed: dict[str, Any], reason: str) -> None:
        with pytest.raises(ProtocolError, match=reason):
            decode_shaped(stream(**shaped_columns(**changed)))

    def test_a_block_larger_than_the_cap_once_read_is_refused(self) -> None:
        with pytest.raises(ProtocolError, match="holds more than 10 bytes once read"):
            decode_shaped(encode_shaped(ShapedBlock((FIRST_LINE,))), cap=10)


class TestCurrentValuesCrossing:
    def test_each_changes_record_crosses_with_only_the_fields_it_has(self) -> None:
        now = {"1#0": {"price": Decimal("9.50"), "note": None}, "2#0": {"sku": "B-2"}, "3#0": None}

        assert decode_current(encode_current(now)) == list(now.items())

    def test_nothing_known_crosses(self) -> None:
        assert decode_current(encode_current({})) == []

    @pytest.mark.parametrize(
        ("columns", "reason"),
        [
            (
                {"_fcon_change_id": [None], "_fcon_absent": ["[]"]},
                "a current record crossed without its _fcon_change_id",
            ),
            ({"_fcon_change_id": ["1#0"]}, "the block has no _fcon_absent column of texts"),
            (
                {"_fcon_change_id": ["1#0"], "_fcon_absent": [None], "price": ["9"]},
                "a value in a field it does not have",
            ),
        ],
        ids=["no-change", "no-absent", "lacking-with-a-value"],
    )
    def test_an_answer_no_host_sends_is_refused(self, columns: dict[str, Any], reason: str) -> None:
        with pytest.raises(ProtocolError, match=reason):
            decode_current(stream(**columns))
