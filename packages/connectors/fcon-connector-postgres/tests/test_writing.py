"""Writing rows into a table: by key, deletes as the flow chose, a slice replaced, rows appended (connector-postgres, design 3, 4).

Spec: postgres-connector, "Rows are written into a table by key", "A delete removes, keeps or
marks the row, as the flow chose", "A slice of a table is replaced by the slice's records", "Rows
are appended, each change a new row", "A missing record of changes stops a delivery before it
writes", "A table a side may not use is named". The shop's table `order_copy` is keyed by
`order_id`.
"""

import logging
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from fcon_connector_postgres.writing import Appender, SliceReplacer, TableWriter
from fcon_sdk.changes import Fail, Outcome, Outcomes
from fcon_sdk.values import Partition

from .conftest import NOW, MakeContext, MakeRole, Shop, block, delete, upsert

pytestmark = pytest.mark.database

ORDER_COPY = "CREATE TABLE order_copy (order_id int PRIMARY KEY, total numeric, deleted_at timestamptz)"


def _totals(shop: Shop, table: str = "order_copy") -> list[tuple[object, object]]:
    return [(row["order_id"], row["total"]) for row in shop.rows(f"SELECT * FROM {table} ORDER BY order_id, total")]  # noqa: S608


def _ready(shop: Shop, *statements: str) -> None:
    shop.create_change_table()
    for statement in (ORDER_COPY, *statements):
        shop.execute(statement)


def test_rows_are_added_or_changed_by_key(shop: Shop, context: MakeContext):
    _ready(shop, "INSERT INTO order_copy VALUES (1002, 50)")
    writer = TableWriter("upsert", table=shop.table("order_copy"), key="order_id")

    outcomes = writer.write(
        context(shop.settings()),
        block(upsert({"order_id": 1001, "total": 20}), upsert({"order_id": 1002, "total": 60})),
    )

    assert outcomes == Outcomes({"1001#0": Outcome("applied"), "1002#0": Outcome("applied")})
    assert _totals(shop) == [(1001, Decimal(20)), (1002, Decimal(60))]


def test_a_row_postgres_refuses_is_set_aside_while_the_rest_are_written(shop: Shop, context: MakeContext):
    _ready(shop, "ALTER TABLE order_copy ADD CONSTRAINT total_is_positive CHECK (total > 0)")
    writer = TableWriter("upsert", table=shop.table("order_copy"), key="order_id")

    outcomes = writer.write(
        context(shop.settings()),
        block(upsert({"order_id": 1001, "total": 20}), upsert({"order_id": 1002, "total": -5})),
    )

    assert outcomes["1002#0"] == Outcome(
        "refused", reason='new row for relation "order_copy" violates check constraint "total_is_positive"'
    )
    assert _totals(shop) == [(1001, Decimal(20))]


def test_a_value_postgres_cannot_read_refuses_the_row_without_quoting_it(shop: Shop, context: MakeContext):
    _ready(shop)
    writer = TableWriter("upsert", table=shop.table("order_copy"), key="order_id")

    outcomes = writer.write(context(shop.settings()), block(upsert({"order_id": 1001, "total": "a-secret-total"})))

    assert outcomes["1001#0"] == Outcome("refused", reason='invalid input syntax for type numeric: "…"')


def test_a_value_of_a_type_the_column_cannot_take_refuses_the_row(shop: Shop, context: MakeContext):
    _ready(shop)
    writer = TableWriter("upsert", table=shop.table("order_copy"), key="order_id")

    outcomes = writer.write(
        context(shop.settings()),
        block(upsert({"order_id": 1001, "total": 20}), upsert({"order_id": 1002, "total": True})),
    )

    assert outcomes["1002#0"] == Outcome(
        "refused", reason='column "total" is of type numeric but expression is of type boolean'
    )
    assert _totals(shop) == [(1001, Decimal(20))]


def test_a_json_value_is_written_as_json(shop: Shop, context: MakeContext):
    _ready(shop, "ALTER TABLE order_copy ADD COLUMN note jsonb, ADD COLUMN lines jsonb")
    writer = TableWriter("upsert", table=shop.table("order_copy"), key="order_id")

    writer.write(context(shop.settings()), block(upsert({"order_id": 1001, "note": {"gift": True}, "lines": [1, 2]})))

    assert shop.rows("SELECT note, lines FROM order_copy") == [{"note": {"gift": True}, "lines": [1, 2]}]


def test_a_delete_removes_the_row_when_the_flow_chose_to(shop: Shop, context: MakeContext):
    _ready(shop, "INSERT INTO order_copy VALUES (1001, 20), (1002, 50)")
    writer = TableWriter("upsert", table=shop.table("order_copy"), key="order_id", deletes="apply")

    assert writer.write(context(shop.settings()), block(delete("1002"))) == Outcomes({"1002#0": Outcome("applied")})
    assert _totals(shop) == [(1001, Decimal(20))]


def test_a_delete_marks_the_row_with_the_time_of_the_delivery_when_the_flow_chose_to(shop: Shop, context: MakeContext):
    _ready(shop, "ALTER TABLE order_copy ADD COLUMN gone_at timestamptz", "INSERT INTO order_copy VALUES (1002, 50)")
    writer = TableWriter(
        "upsert", table=shop.table("order_copy"), key="order_id", deletes="soft", soft_column="gone_at"
    )

    writer.write(context(shop.settings()), block(delete("1002")))

    assert shop.rows("SELECT order_id, gone_at FROM order_copy") == [{"order_id": 1002, "gone_at": NOW}]


def test_a_row_marked_deleted_that_comes_back_is_no_longer_marked(shop: Shop, context: MakeContext):
    _ready(shop, "INSERT INTO order_copy VALUES (1002, 50, '2026-12-01 09:00:00+00')")
    writer = TableWriter("upsert", table=shop.table("order_copy"), key="order_id", deletes="soft")

    outcomes = writer.write(context(shop.settings()), block(upsert({"order_id": 1002, "total": 60})))

    assert outcomes == Outcomes({"1002#0": Outcome("applied")})
    assert shop.rows("SELECT total, deleted_at FROM order_copy") == [{"total": Decimal(60), "deleted_at": None}]


def test_a_record_that_sets_the_mark_itself_keeps_it(shop: Shop, context: MakeContext):
    _ready(shop, "INSERT INTO order_copy VALUES (1002, 50, NULL)")
    writer = TableWriter("upsert", table=shop.table("order_copy"), key="order_id", deletes="soft")
    marked = {"order_id": 1002, "total": 60, "deleted_at": NOW}

    writer.write(context(shop.settings()), block(upsert(marked)))

    assert shop.rows("SELECT total, deleted_at FROM order_copy") == [{"total": Decimal(60), "deleted_at": NOW}]


def test_a_delete_leaves_the_row_when_the_flow_chose_to_skip_deletes(shop: Shop, context: MakeContext):
    # The hub sends a destination that skips deletes none (issue #146); the writer answers one all the same.
    _ready(shop, "INSERT INTO order_copy VALUES (1001, 20), (1002, 50)")
    writer = TableWriter("upsert", table=shop.table("order_copy"), key="order_id", deletes="skip")

    assert writer.write(context(shop.settings()), block(delete("1002"))) == Outcomes(
        {"1002#0": Outcome("already_current")}
    )
    assert _totals(shop) == [(1001, Decimal(20)), (1002, Decimal(50))]


@pytest.mark.parametrize("deletes", ["apply", "soft"])
def test_a_delete_of_a_row_not_there_is_already_current(shop: Shop, context: MakeContext, deletes: str):
    _ready(shop)
    writer = TableWriter("upsert", table=shop.table("order_copy"), key="order_id", deletes=deletes)  # pyright: ignore[reportArgumentType]

    assert writer.write(context(shop.settings()), block(delete("1002"))) == Outcomes(
        {"1002#0": Outcome("already_current")}
    )


def test_a_key_without_a_unique_index_fails_the_block_saying_it_needs_one(shop: Shop, context: MakeContext):
    shop.create_change_table()
    shop.execute("CREATE TABLE order_copy (order_id int, total numeric)")
    writer = TableWriter("upsert", table=shop.table("order_copy"), key="order_id")

    with pytest.raises(Fail, match="needs a unique index on its key order_id"):
        writer.write(context(shop.settings()), block(upsert({"order_id": 1001, "total": 20})))


def test_a_missing_record_of_changes_stops_the_block_before_it_writes(shop: Shop, context: MakeContext):
    shop.execute(ORDER_COPY)
    writer = TableWriter("upsert", table=shop.table("order_copy"), key="order_id")

    with pytest.raises(Fail) as failed:
        writer.write(context(shop.settings()), block(upsert({"order_id": 1001, "total": 20})))

    assert failed.value.reason == (
        f"the record of changes {shop.table('fcon_change')} is missing: create it with the SQL in the package's "
        "README (fcon_connector_postgres/change_table.sql)"
    )
    assert _totals(shop) == []


def test_a_failed_block_logs_the_connection_the_table_and_why(
    shop: Shop, context: MakeContext, caplog: pytest.LogCaptureFixture
):
    shop.execute(ORDER_COPY)
    settings = shop.settings()
    writer = TableWriter("upsert", table=shop.table("order_copy"), key="order_id")

    with caplog.at_level(logging.WARNING), pytest.raises(Fail):
        writer.write(context(settings), block(upsert({"order_id": 1001, "total": 20})))

    assert [record.getMessage() for record in caplog.records] == [
        (
            f"Postgres at {settings.host}/{settings.database}, the table {shop.table('order_copy')}: "
            f"the record of changes {shop.table('fcon_change')} is missing: create it with the SQL in the package's "
            "README (fcon_connector_postgres/change_table.sql)"
        )
    ]


def test_a_table_the_write_user_may_not_write_is_named(shop: Shop, context: MakeContext, login_role: MakeRole):
    _ready(shop)
    user, password = login_role()
    shop.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON fcon_change TO {user}")
    writer = TableWriter("upsert", table=shop.table("order_copy"), key="order_id")

    with pytest.raises(Fail) as refused:
        writer.write(context(shop.settings(user=user, password=password)), block(upsert({"order_id": 1001})))

    assert refused.value.reason == f"the write side may not write the table {shop.table('order_copy')}"


def test_a_record_of_changes_the_write_user_may_not_write_is_named(
    shop: Shop, context: MakeContext, login_role: MakeRole
):
    _ready(shop)
    user, password = login_role()
    shop.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON order_copy TO {user}")
    writer = TableWriter("upsert", table=shop.table("order_copy"), key="order_id")

    with pytest.raises(Fail) as refused:
        writer.write(context(shop.settings(user=user, password=password)), block(upsert({"order_id": 1001})))

    assert refused.value.reason == f"the write side may not write the record of changes {shop.table('fcon_change')}"


def test_a_write_user_with_the_rights_the_readme_names_writes(shop: Shop, context: MakeContext, login_role: MakeRole):
    _ready(shop)
    user, password = login_role()
    shop.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON order_copy, fcon_change TO {user}")
    writer = TableWriter("upsert", table=shop.table("order_copy"), key="order_id")

    outcomes = writer.write(context(shop.settings(user=user, password=password)), block(upsert({"order_id": 1001})))

    assert outcomes == Outcomes({"1001#0": Outcome("applied")})


def test_a_json_value_with_decimals_is_written_with_them_exactly(shop: Shop, context: MakeContext):
    _ready(shop, "ALTER TABLE order_copy ADD COLUMN note jsonb")
    writer = TableWriter("upsert", table=shop.table("order_copy"), key="order_id")

    writer.write(context(shop.settings()), block(upsert({"order_id": 1001, "note": {"price": Decimal("12.50")}})))

    assert shop.rows("SELECT note->>'price' AS price FROM order_copy") == [{"price": "12.50"}]


def test_a_routes_starting_state_replaces_the_slice(shop: Shop, context: MakeContext):
    _ready(shop, *SLICED)
    replacer = SliceReplacer("replace_slice", table=shop.table("order_copy"), key="order_id")
    north = upsert({"order_id": 1001, "total": 11, "store": "north"})

    replacer.write(context(shop.settings()), block(north, kind="starting", partition=NORTH))

    assert _stores(shop) == [(1001, 11, "north"), (2001, 40, "south")]


def test_a_block_that_is_not_a_slices_whole_is_refused_by_replace_slice(shop: Shop, context: MakeContext):
    _ready(shop)
    replacer = SliceReplacer("replace_slice", table=shop.table("order_copy"), key="order_id")

    with pytest.raises(Fail, match="the route must replace slices"):
        replacer.write(context(shop.settings()), block(upsert({"order_id": 1001})))


SLICED = (
    "ALTER TABLE order_copy ADD COLUMN store text",
    "INSERT INTO order_copy VALUES (1001, 10, NULL, 'north'), (1003, 30, NULL, 'north'), (2001, 40, NULL, 'south')",
)
NORTH = Partition({"store": "north"})


def _stores(shop: Shop) -> list[tuple[object, object, object]]:
    return [
        (row["order_id"], row["total"], row["store"]) for row in shop.rows("SELECT * FROM order_copy ORDER BY order_id")
    ]


def test_a_slice_is_replaced_by_its_records_leaving_the_other_slices(shop: Shop, context: MakeContext):
    _ready(shop, *SLICED)
    replacer = SliceReplacer("replace_slice", table=shop.table("order_copy"), key="order_id")
    north = [upsert({"order_id": 1001, "total": 11, "store": "north"}), upsert({"order_id": 1002, "store": "north"})]

    replacer.write(context(shop.settings()), block(*north, kind="complete", partition=NORTH))

    assert _stores(shop) == [(1001, 11, "north"), (1002, None, "north"), (2001, 40, "south")]


def test_an_empty_slice_removes_every_row_of_the_slice(shop: Shop, context: MakeContext):
    _ready(shop, *SLICED)
    replacer = SliceReplacer("replace_slice", table=shop.table("order_copy"), key="order_id")

    assert replacer.write(context(shop.settings()), block(kind="complete", partition=NORTH)) == Outcomes()
    assert _stores(shop) == [(2001, 40, "south")]


def test_only_the_first_block_of_a_slice_removes_its_rows(shop: Shop, context: MakeContext):
    _ready(shop, *SLICED)
    replacer = SliceReplacer("replace_slice", table=shop.table("order_copy"), key="order_id")
    second = block(
        upsert({"order_id": 1002, "store": "north"}, block_no=1), block_no=1, kind="complete", partition=NORTH
    )

    replacer.write(context(shop.settings()), second)

    assert [order for order, _, _ in _stores(shop)] == [1001, 1002, 1003, 2001]


DAYS = (
    "ALTER TABLE order_copy ADD COLUMN ordered_at timestamptz",
    "INSERT INTO order_copy VALUES (1001, 10, NULL, '2026-12-19 23:00+00'), (1002, 20, NULL, '2026-12-20 08:00+00')",
)
DECEMBER_20 = Partition({"day": "2026-12-20"}, datetime(2026, 12, 20, tzinfo=UTC), datetime(2026, 12, 21, tzinfo=UTC))


def test_a_day_slice_is_the_rows_of_its_time_column_on_that_day(shop: Shop, context: MakeContext):
    _ready(shop, *DAYS)
    replacer = SliceReplacer("replace_slice", table=shop.table("order_copy"), key="order_id", time_column="ordered_at")

    replacer.write(context(shop.settings()), block(kind="complete", partition=DECEMBER_20))

    assert [order for order, _ in _totals(shop)] == [1001]


def test_a_day_slice_of_a_date_column_is_that_day_in_utc_whatever_the_users_time_zone(
    shop: Shop, context: MakeContext, login_role: MakeRole
):
    _ready(
        shop,
        "ALTER TABLE order_copy ADD COLUMN ordered_on date",
        "INSERT INTO order_copy VALUES (1001, 10, NULL, '2026-12-19'), (1002, 20, NULL, '2026-12-20')",
    )
    user, password = login_role()
    shop.execute(f"ALTER ROLE {user} SET TIME ZONE 'Asia/Kolkata'")
    shop.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON order_copy, fcon_change TO {user}")
    replacer = SliceReplacer("replace_slice", table=shop.table("order_copy"), key="order_id", time_column="ordered_on")

    replacer.write(context(shop.settings(user=user, password=password)), block(kind="complete", partition=DECEMBER_20))

    assert [order for order, _ in _totals(shop)] == [1001]


def test_a_slice_with_a_time_range_needs_the_tables_time_column(shop: Shop, context: MakeContext):
    _ready(shop, *DAYS)
    replacer = SliceReplacer("replace_slice", table=shop.table("order_copy"), key="order_id")

    with pytest.raises(Fail, match="name the table's time column with time_column="):
        replacer.write(context(shop.settings()), block(kind="complete", partition=DECEMBER_20))


ORDER_LOG = "CREATE TABLE order_log (order_id int, total numeric, logged_at timestamptz DEFAULT now())"


def test_an_append_adds_a_row_for_each_change_keeping_those_there(shop: Shop, context: MakeContext):
    _ready(shop, ORDER_LOG, "INSERT INTO order_log VALUES (1002, 50)")
    appender = Appender("append", table=shop.table("order_log"), key="order_id")

    appender.write(context(shop.settings()), block(upsert({"order_id": 1002, "total": 60})))

    assert _totals(shop, "order_log") == [(1002, Decimal(50)), (1002, Decimal(60))]


def test_an_append_sent_again_appends_nothing_twice(shop: Shop, context: MakeContext):
    _ready(shop, ORDER_LOG)
    appender = Appender("append", table=shop.table("order_log"), key="order_id")
    sent = block(upsert({"order_id": 1002, "total": 60}))
    appender.write(context(shop.settings()), sent)

    again = appender.write(context(shop.settings()), sent)

    assert (again, _totals(shop, "order_log")) == (
        Outcomes({"1002#0": Outcome("already_current")}),
        [(1002, Decimal(60))],
    )


def test_an_append_postgres_refuses_is_set_aside(shop: Shop, context: MakeContext):
    _ready(shop, ORDER_LOG, "ALTER TABLE order_log ALTER COLUMN total SET NOT NULL")
    appender = Appender("append", table=shop.table("order_log"), key="order_id")

    outcomes = appender.write(context(shop.settings()), block(upsert({"order_id": 1002})))

    assert outcomes["1002#0"].status == "refused"


def test_a_delete_sent_to_an_append_leaves_the_rows(shop: Shop, context: MakeContext):
    # An append skips deletes, so the hub sends it none (issue #146); it answers one all the same.
    _ready(shop, ORDER_LOG, "INSERT INTO order_log VALUES (1002, 50)")
    appender = Appender("append", table=shop.table("order_log"), key="order_id")

    outcomes = appender.write(context(shop.settings()), block(delete("1002")))

    assert (outcomes, _totals(shop, "order_log")) == (
        Outcomes({"1002#0": Outcome("already_current")}),
        [(1002, Decimal(50))],
    )
