"""The core's table transform rule: a block's upserts shaped at once as an Arrow table (`fcon_sdk.core.table_transforms`; spec route-transforms)."""

# pyarrow ships no type information, and makes its compute functions at import, so pyright cannot follow its calls.
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false, reportAttributeAccessIssue=false

from decimal import Decimal
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc
import pytest

import fcon_sdk as fc
from fcon_sdk.changes import Op
from fcon_sdk.core.keys import change_id
from fcon_sdk.core.table_transforms import table_transformed

KEY = "order_id"


def order(key: str, total: str, op: Op = "upsert") -> fc.Change:
    """An order's source change with its total."""
    record = {KEY: int(key), "total": Decimal(total)}
    return fc.Change(change_id(key), op, key, record, f"idem-{key}")


def made_of(*changes: fc.Change) -> list[tuple[fc.Change, list[fc.Change]]]:
    """Each change beside the one piece its record transforms (none here) made of it."""
    return [(change, [change]) for change in changes]


def records(made: list[tuple[fc.Change, list[fc.Change]]]) -> list[tuple[str, list[object]]]:
    """Each source key beside its pieces' records."""
    return [(change.key, [piece.record for piece in pieces]) for change, pieces in made]


def whole_totals(table: Any, ctx: fc.Context) -> Any:
    whole = pc.cast(pc.round(table["total"], round_mode="half_up"), pa.int64())
    return table.set_column(table.schema.get_field_index("total"), "total", whole)


def twice(table: Any, ctx: fc.Context) -> Any:
    return pa.concat_tables([table, table])


def without_key(table: Any, ctx: fc.Context) -> Any:
    return table.drop([KEY])


def nothing(table: Any, ctx: fc.Context) -> object:
    return None


def oops(table: Any, ctx: fc.Context) -> object:
    return "oops"


def test_each_upsert_gets_the_row_of_its_key(ctx: fc.Context):
    made = table_transformed(made_of(order("1001", "12.50"), order("1002", "7.20")), [whole_totals], ctx, KEY)
    assert records(made) == [("1001", [{KEY: 1001, "total": 13}]), ("1002", [{KEY: 1002, "total": 7}])]


def test_the_nth_row_of_a_key_is_its_nth_piece(ctx: fc.Context):
    made = table_transformed(made_of(order("1001", "12.50")), [twice], ctx, KEY)
    assert records(made) == [("1001", [{KEY: 1001, "total": Decimal("12.50")}] * 2)]


def test_a_delete_passes_through_untouched(ctx: fc.Context):
    seen: list[int] = []

    def counting(table: Any, ctx: fc.Context) -> Any:
        seen.append(table.num_rows)
        return table

    deleted = order("1002", "7.20", op="delete")
    made = table_transformed(made_of(order("1001", "12.50"), deleted), [counting], ctx, KEY)
    assert (seen, made[1]) == ([1], (deleted, [deleted]))


def test_a_block_without_upserts_is_not_given_to_the_table_transform(ctx: fc.Context):
    deleted = made_of(order("1002", "7.20", op="delete"))
    assert table_transformed(deleted, [twice, nothing], ctx, KEY) == deleted


def test_a_table_without_the_key_column_is_refused(ctx: fc.Context):
    with pytest.raises(TypeError, match="a table transform returned a table without order_id, the dataset's key"):
        table_transformed(made_of(order("1001", "12.50")), [without_key], ctx, KEY)


def test_a_key_the_block_did_not_have_is_refused(ctx: fc.Context):
    def renumbered(table: Any, ctx: fc.Context) -> Any:
        return table.set_column(0, KEY, pa.array([9999]))

    with pytest.raises(TypeError, match="a table transform returned the key 9999, which the block did not have"):
        table_transformed(made_of(order("1001", "12.50")), [renumbered], ctx, KEY)


def test_a_value_that_is_not_a_table_is_refused(ctx: fc.Context):
    with pytest.raises(TypeError, match="a table transform returned 'oops', not an Arrow table"):
        table_transformed(made_of(order("1001", "12.50")), [oops], ctx, KEY)
