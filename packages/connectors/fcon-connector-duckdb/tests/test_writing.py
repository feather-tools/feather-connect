"""Writing rows into a DuckDB table: by key, deletes as the flow chose, a slice replaced, rows appended (design 1 and 2).

Spec: duckdb-connector, "Rows are written into a DuckDB table by key", "A delete removes, keeps or
marks the DuckDB row, as the flow chose", "A slice of a DuckDB table is replaced by the slice's
records", "Rows are appended to a DuckDB table, each change a new row", "A missing record of changes
stops a delivery to DuckDB before it writes". The shop's table `order_copy` is keyed by `order_id`,
with no index on it.
"""

import logging
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

from fcon_connector_duckdb.writing import Appender, SliceReplacer, TableWriter
from fcon_sdk.changes import Change, Fail, Outcome, Outcomes
from fcon_sdk.connectors import Deletes
from fcon_sdk.testing.connector_kit import check_resend_after_crash, check_resend_after_retry
from fcon_sdk.values import Partition

from .conftest import NOW, MakeContext, Shop, block, delete, upsert

APPLIED, ALREADY_CURRENT = Outcome("applied"), Outcome("already_current")
ORDER_COPY = "CREATE TABLE order_copy (order_id INTEGER, total DECIMAL(10, 2), deleted_at TIMESTAMPTZ)"


def _totals(shop: Shop, table: str = "order_copy") -> list[tuple[object, object]]:
    return [(row["order_id"], row["total"]) for row in shop.rows(f"SELECT * FROM {table} ORDER BY order_id, total")]  # noqa: S608


def _ready(shop: Shop, *statements: str) -> None:
    shop.create_change_table()
    for statement in (ORDER_COPY, *statements):
        shop.execute(statement)


def _writer(deletes: Deletes = "apply", soft_column: str = "deleted_at") -> TableWriter:
    return TableWriter("upsert", table="order_copy", key="order_id", deletes=deletes, soft_column=soft_column)


def test_rows_are_added_or_changed_by_key(shop: Shop, context: MakeContext):
    _ready(shop, "INSERT INTO order_copy VALUES (1002, 50, NULL)")

    outcomes = _writer().write(
        context(shop.settings()),
        block(upsert({"order_id": 1001, "total": 20}), upsert({"order_id": 1002, "total": Decimal("60.10")})),
    )

    assert outcomes == Outcomes({"1001#0": APPLIED, "1002#0": APPLIED})
    assert _totals(shop) == [(1001, Decimal(20)), (1002, Decimal("60.10"))]


def test_a_table_keyed_by_a_primary_key_is_written_by_it_too(shop: Shop, context: MakeContext):
    shop.create_change_table()
    shop.execute("CREATE TABLE order_copy (order_id INTEGER PRIMARY KEY, total DECIMAL(10, 2))")
    shop.execute("INSERT INTO order_copy VALUES (1002, 50)")

    _writer().write(
        context(shop.settings()), block(upsert({"order_id": 1002, "total": 60}), upsert({"order_id": 1003}))
    )

    assert _totals(shop) == [(1002, Decimal(60)), (1003, None)]


def test_a_table_in_a_schema_of_its_own_is_written(shop: Shop, context: MakeContext):
    shop.execute("CREATE SCHEMA reports")
    shop.create_change_table("reports.changes")
    shop.execute('CREATE TABLE reports."Order ""Copy""" (order_id INTEGER, "a total" INTEGER)')
    writer = TableWriter("upsert", table='reports.Order "Copy"', key="order_id")

    writer.write(
        context(shop.settings(change_table="reports.changes")), block(upsert({"order_id": 1001, "a total": 20}))
    )

    assert shop.rows('FROM reports."Order ""Copy"""') == [{"order_id": 1001, "a total": 20}]


def test_records_with_other_fields_each_change_only_their_own(shop: Shop, context: MakeContext):
    _ready(
        shop, "ALTER TABLE order_copy ADD COLUMN store VARCHAR", "INSERT INTO order_copy VALUES (1002, 50, NULL, 'x')"
    )

    _writer().write(
        context(shop.settings()),
        block(upsert({"order_id": 1001, "store": "north"}), upsert({"order_id": 1002, "total": 60})),
    )

    assert shop.rows("SELECT order_id, total, store FROM order_copy ORDER BY order_id") == [
        {"order_id": 1001, "total": None, "store": "north"},
        {"order_id": 1002, "total": Decimal(60), "store": "x"},
    ]


def test_a_record_without_its_key_field_is_written_under_the_hubs_key(shop: Shop, context: MakeContext):
    _ready(shop)
    change = Change("1001#0", "upsert", "1001", {"total": 20}, "a-key")

    _writer().write(context(shop.settings()), block(change))

    assert _totals(shop) == [(1001, Decimal(20))]


def test_of_two_changes_of_one_key_in_a_block_the_last_wins(shop: Shop, context: MakeContext):
    _ready(shop)
    first, last = (
        Change(f"1001#{piece}", "upsert", "1001", {"order_id": 1001, "total": total}, f"key-{piece}")
        for piece, total in ((0, 20), (1, 30))
    )

    outcomes = _writer().write(context(shop.settings()), block(first, last))

    assert (outcomes, _totals(shop)) == ({"1001#0": APPLIED, "1001#1": APPLIED}, [(1001, Decimal(30))])


def test_two_spellings_of_one_key_are_one_row(shop: Shop, context: MakeContext):
    _ready(shop)

    _writer().write(
        context(shop.settings()),
        block(upsert({"order_id": "01001", "total": 20}), upsert({"order_id": "1001", "total": 30})),
    )

    assert _totals(shop) == [(1001, Decimal(30))]


@pytest.mark.parametrize(
    ("column", "value", "kept"),
    [
        ("VARCHAR", "it's \"so\"\n", "it's \"so\"\n"),
        ("BOOLEAN", True, True),
        ("DOUBLE", 0.1, 0.1),
        ("DATE", date(2026, 12, 26), date(2026, 12, 26)),
        ("TIMESTAMPTZ", datetime(2026, 12, 26, 9, tzinfo=UTC), datetime(2026, 12, 26, 9, tzinfo=UTC)),
        ("TIMESTAMP", datetime(2026, 12, 26, 9, tzinfo=UTC), datetime(2026, 12, 26, 9)),
        ("JSON", {"price": Decimal("12.50")}, '{"price":12.50}'),
        ("JSON", "hello", '"hello"'),
        ("JSON", "123", '"123"'),
        ("VARCHAR[]", ["a, b", None], ["a, b", None]),
        ("DECIMAL(38, 4)", Decimal("1234567890123456789012345678901234.5678"),
         Decimal("1234567890123456789012345678901234.5678")),
        ("VARCHAR", None, None),
    ],
)  # fmt: skip
def test_a_value_is_written_as_its_columns_type(
    shop: Shop, context: MakeContext, column: str, value: object, kept: object
):
    _ready(shop, f"ALTER TABLE order_copy ADD COLUMN held {column}")

    _writer().write(context(shop.settings()), block(upsert({"order_id": 1001, "held": value})))

    assert shop.rows("SELECT held FROM order_copy") == [{"held": kept}]


def test_a_value_that_does_not_fit_refuses_its_row_naming_the_column_never_the_value(shop: Shop, context: MakeContext):
    _ready(shop)

    outcomes = _writer().write(
        context(shop.settings()),
        block(
            upsert({"order_id": 1001, "total": "a-secret-total"}),
            upsert({"order_id": 1002, "total": True}),
            upsert({"order_id": 1003, "total": 20}),
        ),
    )

    refused = Outcome("refused", reason="total: the value doesn't fit the column's type DECIMAL(10,2)")
    assert outcomes == Outcomes({"1001#0": refused, "1002#0": refused, "1003#0": APPLIED})
    assert _totals(shop) == [(1003, Decimal(20))]


def test_a_key_that_does_not_fit_refuses_its_row(shop: Shop, context: MakeContext):
    _ready(shop)

    outcomes = _writer().write(context(shop.settings()), block(upsert({"order_id": "north-1"}), delete("north-2")))

    refused = Outcome("refused", reason="order_id: the value doesn't fit the column's type INTEGER")
    assert outcomes == Outcomes({"north-1#0": refused, "north-2#0": refused})


def test_rows_duckdb_refuses_are_set_aside_while_the_rest_are_written(shop: Shop, context: MakeContext):
    _ready(shop, "DROP TABLE order_copy", "CREATE TABLE order_copy (order_id INTEGER, total INTEGER CHECK (total > 0))")
    orders = [upsert({"order_id": 1000 + n, "total": -5 if n in {2, 7} else n}) for n in range(1, 10)]

    outcomes = _writer().write(context(shop.settings()), block(*orders))

    assert {change_id for change_id, outcome in outcomes.items() if outcome.status == "refused"} == {"1002#0", "1007#0"}
    assert outcomes["1002#0"].reason == "CHECK constraint failed on table … with expression CHECK((total > …))"
    assert [order for order, _ in _totals(shop)] == [1001, 1003, 1004, 1005, 1006, 1008, 1009]


def test_a_row_that_repeats_a_unique_value_is_refused_without_quoting_it(shop: Shop, context: MakeContext):
    _ready(shop, "ALTER TABLE order_copy ADD COLUMN email VARCHAR", "CREATE UNIQUE INDEX emails ON order_copy (email)")

    outcomes = _writer().write(
        context(shop.settings()),
        block(
            upsert({"order_id": 1001, "email": "ana@example.test"}),
            upsert({"order_id": 1002, "email": "ana@example.test"}),
        ),
    )

    why = "PRIMARY KEY or UNIQUE constraint violation: duplicate key …"
    assert outcomes == Outcomes({"1001#0": APPLIED, "1002#0": Outcome("refused", reason=why)})


def test_a_block_whose_every_row_is_refused_is_recorded_as_written(shop: Shop, context: MakeContext):
    _ready(shop, "DROP TABLE order_copy", "CREATE TABLE order_copy (order_id INTEGER, total INTEGER NOT NULL)")

    outcomes = _writer().write(context(shop.settings()), block(upsert({"order_id": 1001}), upsert({"order_id": 1002})))

    assert {outcome.status for outcome in outcomes.values()} == {"refused"}
    assert shop.rows("SELECT op FROM fcon_change") == [{"op": "written"}]


def test_a_row_another_table_refers_to_is_changed(shop: Shop, context: MakeContext):
    _ready(
        shop,
        "DROP TABLE order_copy",
        "CREATE TABLE order_copy (order_id INTEGER PRIMARY KEY, total DECIMAL(10, 2))",
        "CREATE TABLE lines (order_id INTEGER REFERENCES order_copy (order_id))",
        "INSERT INTO order_copy VALUES (1002, 50)",
        "INSERT INTO lines VALUES (1002)",
    )
    changed, named = upsert({"order_id": 1002, "total": 60}), upsert({"order_id": 1002}, block_no=1)

    first = _writer().write(context(shop.settings()), block(changed))
    second = _writer().write(context(shop.settings()), block(named, block_no=1))

    assert (first, second) == (Outcomes({"1002#0": APPLIED}), Outcomes({"1002#0": APPLIED}))
    assert _totals(shop) == [(1002, Decimal(60))]


def test_a_fraction_is_refused_by_a_column_of_whole_numbers_not_rounded(shop: Shop, context: MakeContext):
    _ready(shop, "ALTER TABLE order_copy ADD COLUMN pieces INTEGER")
    sent = block(
        upsert({"order_id": "1.2"}),
        upsert({"order_id": 1002, "pieces": Decimal("20.7")}),
        upsert({"order_id": 1003, "pieces": 20.0}),
    )

    outcomes = _writer().write(context(shop.settings()), sent)

    assert outcomes == Outcomes({
        "1.2#0": Outcome("refused", reason="order_id: the value doesn't fit the column's type INTEGER"),
        "1002#0": Outcome("refused", reason="pieces: the value doesn't fit the column's type INTEGER"),
        "1003#0": APPLIED,
    })  # fmt: skip
    assert shop.rows("SELECT order_id, pieces FROM order_copy") == [{"order_id": 1003, "pieces": 20}]


def test_a_field_the_table_has_no_column_for_fails_the_block(shop: Shop, context: MakeContext):
    _ready(shop)

    with pytest.raises(Fail, match="^the table order_copy has no column colour$"):
        _writer().write(context(shop.settings()), block(upsert({"order_id": 1001, "colour": "red"})))


def test_a_missing_table_is_named(shop: Shop, context: MakeContext):
    shop.create_change_table()

    with pytest.raises(Fail, match="^there is no table order_copy in the database$"):
        _writer().write(context(shop.settings()), block(upsert({"order_id": 1001})))


def test_a_table_without_the_key_or_the_column_that_marks_a_delete_is_refused(shop: Shop, context: MakeContext):
    _ready(shop)

    with pytest.raises(Fail, match="^the table order_copy has no column gone_at$"):
        _writer("soft", "gone_at").write(context(shop.settings()), block(delete("1001")))
    with pytest.raises(Fail, match="^the table order_copy has no column number$"):
        TableWriter("upsert", table="order_copy", key="number").write(context(shop.settings()), block())


def test_a_key_with_several_rows_fails_the_block_changing_none(shop: Shop, context: MakeContext):
    _ready(shop, "INSERT INTO order_copy VALUES (1002, 50, NULL), (1002, 51, NULL)")

    with pytest.raises(Fail, match="needs one row for each"):
        _writer().write(context(shop.settings()), block(upsert({"order_id": 1002, "total": 60})))

    assert _totals(shop) == [(1002, Decimal(50)), (1002, Decimal(51))]


def test_a_delete_removes_the_row_when_the_flow_chose_to(shop: Shop, context: MakeContext):
    _ready(shop, "INSERT INTO order_copy VALUES (1001, 20, NULL), (1002, 50, NULL)")

    assert _writer("apply").write(context(shop.settings()), block(delete("1002"))) == Outcomes({"1002#0": APPLIED})
    assert _totals(shop) == [(1001, Decimal(20))]


def test_a_delete_marks_the_row_with_the_time_of_the_delivery_when_the_flow_chose_to(shop: Shop, context: MakeContext):
    _ready(
        shop, "ALTER TABLE order_copy ADD COLUMN gone_at TIMESTAMPTZ", "INSERT INTO order_copy (order_id) VALUES (1002)"
    )

    _writer("soft", "gone_at").write(context(shop.settings()), block(delete("1002")))

    assert shop.rows("SELECT order_id, gone_at FROM order_copy") == [{"order_id": 1002, "gone_at": NOW}]


def test_a_row_marked_deleted_that_comes_back_is_no_longer_marked(shop: Shop, context: MakeContext):
    _ready(shop, "INSERT INTO order_copy VALUES (1002, 50, '2026-12-01 09:00:00+00')")

    outcomes = _writer("soft").write(context(shop.settings()), block(upsert({"order_id": 1002, "total": 60})))

    assert outcomes == Outcomes({"1002#0": APPLIED})
    assert shop.rows("SELECT total, deleted_at FROM order_copy") == [{"total": Decimal(60), "deleted_at": None}]


def test_a_delete_leaves_the_row_when_the_flow_chose_to_skip_deletes(shop: Shop, context: MakeContext):
    # The hub sends a destination that skips deletes none (issue #146); the writer answers one all the same.
    _ready(shop, "INSERT INTO order_copy VALUES (1002, 50, NULL)")

    assert _writer("skip").write(context(shop.settings()), block(delete("1002"))) == Outcomes(
        {"1002#0": ALREADY_CURRENT}
    )
    assert _totals(shop) == [(1002, Decimal(50))]


@pytest.mark.parametrize("deletes", ["apply", "soft"])
def test_a_delete_of_a_row_not_there_is_already_current(shop: Shop, context: MakeContext, deletes: Deletes):
    _ready(shop)

    assert _writer(deletes).write(context(shop.settings()), block(delete("1002"))) == Outcomes(
        {"1002#0": ALREADY_CURRENT}
    )
    assert shop.rows("SELECT op FROM fcon_change") == [{"op": "written"}]


def test_a_missing_record_of_changes_stops_the_block_before_it_writes(
    shop: Shop, context: MakeContext, caplog: pytest.LogCaptureFixture
):
    shop.execute(ORDER_COPY)
    why = (
        "the record of changes main.fcon_change is missing: create it with the SQL in the package's "
        "README (fcon_connector_duckdb/change_table.sql)"
    )

    with caplog.at_level(logging.WARNING), pytest.raises(Fail) as failed:
        _writer().write(context(shop.settings()), block(upsert({"order_id": 1001, "total": 20})))

    assert (failed.value.reason, _totals(shop)) == (why, [])
    assert [record.getMessage() for record in caplog.records] == [f"DuckDB at {shop.path}, the table order_copy: {why}"]


@pytest.mark.parametrize("check", [check_resend_after_crash, check_resend_after_retry])
@pytest.mark.parametrize("writer", [_writer(), Appender("append", table="order_copy", key="order_id")])
def test_a_block_sent_again_writes_nothing_twice(shop: Shop, context: MakeContext, check: Any, writer: TableWriter):
    _ready(shop)
    orders = [{"order_id": 1000 + n, "total": n} for n in range(5)]

    check(
        writer,
        orders,
        lambda: [row["order_id"] for row in shop.rows("SELECT order_id FROM order_copy")],
        key="order_id",
        ctx=context(shop.settings()),
    )


SLICED = (
    "ALTER TABLE order_copy ADD COLUMN store VARCHAR",
    "INSERT INTO order_copy VALUES (1001, 10, NULL, 'north'), (1003, 30, NULL, 'north'), (2001, 40, NULL, 'south')",
)
NORTH = Partition({"store": "north"})
REPLACER = SliceReplacer("replace_slice", table="order_copy", key="order_id")


def _stores(shop: Shop) -> list[tuple[object, object, object]]:
    return [
        (row["order_id"], row["total"], row["store"]) for row in shop.rows("SELECT * FROM order_copy ORDER BY order_id")
    ]


@pytest.mark.parametrize("kind", ["complete", "starting"])
def test_a_slice_is_replaced_by_its_records_leaving_the_other_slices(shop: Shop, context: MakeContext, kind: Any):
    _ready(shop, *SLICED)
    north = [upsert({"order_id": 1001, "total": 11, "store": "north"}), upsert({"order_id": 1002, "store": "north"})]

    REPLACER.write(context(shop.settings()), block(*north, kind=kind, partition=NORTH))

    assert _stores(shop) == [(1001, 11, "north"), (1002, None, "north"), (2001, 40, "south")]


def test_a_dataset_not_split_replaces_the_whole_table(shop: Shop, context: MakeContext):
    _ready(shop, *SLICED)

    REPLACER.write(context(shop.settings()), block(upsert({"order_id": 3001}), kind="complete"))

    assert _stores(shop) == [(3001, None, None)]


def test_an_empty_slice_removes_every_row_of_the_slice(shop: Shop, context: MakeContext):
    _ready(shop, *SLICED)

    assert REPLACER.write(context(shop.settings()), block(kind="complete", partition=NORTH)) == Outcomes()
    assert _stores(shop) == [(2001, 40, "south")]


def test_only_the_first_block_of_a_slice_removes_its_rows(shop: Shop, context: MakeContext):
    _ready(shop, *SLICED)
    added = upsert({"order_id": 1002, "store": "north"}, block_no=1)

    REPLACER.write(context(shop.settings()), block(added, block_no=1, kind="complete", partition=NORTH))

    assert [order for order, _, _ in _stores(shop)] == [1001, 1002, 1003, 2001]


def test_a_block_that_is_not_a_slices_whole_is_refused_by_replace_slice(shop: Shop, context: MakeContext):
    _ready(shop)

    with pytest.raises(Fail, match="the route must replace slices"):
        REPLACER.write(context(shop.settings()), block(upsert({"order_id": 1001})))


@pytest.mark.parametrize("rows", ["(1001, 10, NULL, 'north'), (1001, 11, NULL, 'north')", "(NULL, 10, NULL, 'north')"])
def test_a_slice_whose_rows_cannot_be_told_apart_is_not_removed(shop: Shop, context: MakeContext, rows: str):
    _ready(shop, SLICED[0], f"INSERT INTO order_copy VALUES {rows}")  # noqa: S608

    with pytest.raises(Fail, match="needs one row for each"):
        REPLACER.write(context(shop.settings()), block(kind="complete", partition=NORTH))

    assert _stores(shop) != []


def test_a_slice_split_by_a_value_the_table_has_no_column_for_is_refused(shop: Shop, context: MakeContext):
    _ready(shop)

    with pytest.raises(Fail, match="^the table order_copy has no column store, which its slices are split by$"):
        REPLACER.write(context(shop.settings()), block(kind="complete", partition=NORTH))


DECEMBER_20 = Partition({"day": "2026-12-20"}, datetime(2026, 12, 20, tzinfo=UTC), datetime(2026, 12, 21, tzinfo=UTC))


@pytest.mark.parametrize("column", ["TIMESTAMPTZ", "TIMESTAMP", "DATE"])
def test_a_day_slice_is_the_rows_of_its_time_column_on_that_day_in_utc(shop: Shop, context: MakeContext, column: str):
    _ready(
        shop,
        f"ALTER TABLE order_copy ADD COLUMN ordered_at {column}",
        "INSERT INTO order_copy VALUES (1001, 10, NULL, '2026-12-19 23:00:00'), (1002, 20, NULL, '2026-12-20 08:00:00')",
    )
    replacer = SliceReplacer("replace_slice", table="order_copy", key="order_id", time_column="ordered_at")

    replacer.write(context(shop.settings()), block(kind="complete", partition=DECEMBER_20))

    assert [order for order, _ in _totals(shop)] == [1001]


def test_a_slice_with_a_time_range_needs_the_tables_time_column(shop: Shop, context: MakeContext):
    _ready(shop)

    with pytest.raises(Fail, match="name the table's time column with time_column="):
        REPLACER.write(context(shop.settings()), block(kind="complete", partition=DECEMBER_20))


ORDER_LOG = (
    "CREATE TABLE order_log (order_id INTEGER, total DECIMAL(10, 2) NOT NULL, logged_at TIMESTAMPTZ DEFAULT now())"
)
LOG = Appender("append", table="order_log", key="order_id")


def test_an_append_adds_a_row_for_each_change_keeping_those_there(shop: Shop, context: MakeContext):
    _ready(shop, ORDER_LOG, "INSERT INTO order_log VALUES (1002, 50, NULL)")

    LOG.write(context(shop.settings()), block(upsert({"order_id": 1002, "total": 60})))

    assert _totals(shop, "order_log") == [(1002, Decimal(50)), (1002, Decimal(60))]


def test_an_append_sent_again_appends_nothing_twice(shop: Shop, context: MakeContext):
    _ready(shop, ORDER_LOG)
    first = upsert({"order_id": 1002, "total": 60})
    LOG.write(context(shop.settings()), block(first))

    again = LOG.write(context(shop.settings()), block(first, upsert({"order_id": 1003, "total": 70})))

    assert again == Outcomes({"1002#0": ALREADY_CURRENT, "1003#0": APPLIED})
    assert _totals(shop, "order_log") == [(1002, Decimal(60)), (1003, Decimal(70))]
    assert LOG.write(context(shop.settings()), block(first)) == Outcomes({"1002#0": ALREADY_CURRENT})
    assert len(_totals(shop, "order_log")) == 2


def test_an_append_duckdb_refuses_is_set_aside(shop: Shop, context: MakeContext):
    _ready(shop, ORDER_LOG)

    outcomes = LOG.write(
        context(shop.settings()), block(upsert({"order_id": 1001, "total": 10}), upsert({"order_id": 1002}))
    )

    why = "NOT NULL constraint failed: order_log.total"
    assert outcomes == Outcomes({"1001#0": APPLIED, "1002#0": Outcome("refused", reason=why)})
    assert _totals(shop, "order_log") == [(1001, Decimal(10))]


def test_a_delete_sent_to_an_append_leaves_the_rows(shop: Shop, context: MakeContext):
    # An append skips deletes, so the hub sends it none (issue #146); it answers one all the same.
    _ready(shop, ORDER_LOG, "INSERT INTO order_log VALUES (1002, 50, NULL), (1002, 60, NULL)")

    outcomes = LOG.write(context(shop.settings()), block(delete("1002")))

    assert outcomes == Outcomes({"1002#0": ALREADY_CURRENT})
    assert _totals(shop, "order_log") == [(1002, Decimal(50)), (1002, Decimal(60))]
