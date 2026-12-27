"""The record of changes: a delivery reversed, pruned past 30 days, a change found again (connector-duckdb, design 6; ADR 0042).

Spec: duckdb-connector, "A delivery written to DuckDB can be reversed for 30 days".
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import duckdb
import pytest

from fcon_connector_duckdb import change_table
from fcon_connector_duckdb.writing import Appender, SliceReplacer, TableWriter
from fcon_sdk.changes import Change, Fail, Outcome, Outcomes
from fcon_sdk.connectors import Deletes
from fcon_sdk.engine.clock import ControlledClock
from fcon_sdk.values import Partition

from .conftest import NOW, MakeContext, Shop, block, delete, upsert

ORDER_COPY = (
    "CREATE TABLE order_copy (order_id INTEGER, total DECIMAL(10, 2), store VARCHAR, deleted_at TIMESTAMPTZ,"
    " tags VARCHAR[], at_till TIMESTAMP_NS, doubled DECIMAL(12, 2) GENERATED ALWAYS AS (total * 2))"
)
ORDER_1002 = (
    "INSERT INTO order_copy (order_id, total, store, tags, at_till)"
    " VALUES (1002, 50.10, 'north', ['a, b', NULL, '''q'''], '2026-12-20 10:00:00.123456789')"
)
WRITER = TableWriter("upsert", table="order_copy", key="order_id")
REPLACER = SliceReplacer("replace_slice", table="order_copy", key="order_id")
NORTH = Partition({"store": "north"})


def _ready(shop: Shop, *statements: str) -> None:
    shop.create_change_table()
    for statement in (ORDER_COPY, *statements):
        shop.execute(statement)


def _orders(shop: Shop) -> list[dict[str, object]]:
    return shop.rows("SELECT * REPLACE (CAST(at_till AS VARCHAR) AS at_till) FROM order_copy ORDER BY order_id")


def test_a_changed_row_gets_every_value_back_and_an_added_one_is_removed(shop: Shop, context: MakeContext):
    _ready(shop, ORDER_1002)
    before = _orders(shop)
    ctx = context(shop.settings())
    sent = block(
        upsert({"order_id": 1002, "total": 60, "tags": ["c"], "store": None}), upsert({"order_id": 1003, "total": 5})
    )
    WRITER.write(ctx, sent)

    assert WRITER.reverse(ctx, sent) == Outcomes.all_applied(sent)
    assert _orders(shop) == before


def test_a_reverse_sent_again_changes_nothing_twice(shop: Shop, context: MakeContext):
    _ready(shop, ORDER_1002)
    ctx = context(shop.settings())
    sent = block(upsert({"order_id": 1002, "total": 60}))
    WRITER.write(ctx, sent)
    WRITER.reverse(ctx, sent)
    shop.execute("UPDATE order_copy SET total = 70")  # someone's change after the reverse

    WRITER.reverse(ctx, sent)

    assert shop.rows("SELECT total FROM order_copy") == [{"total": Decimal(70)}]


def test_a_block_sent_again_keeps_the_row_as_it_was_before_the_first(shop: Shop, context: MakeContext):
    _ready(shop, ORDER_1002)
    before = _orders(shop)
    ctx = context(shop.settings())
    sent = block(upsert({"order_id": 1002, "total": 60}))
    WRITER.write(ctx, sent)
    WRITER.write(ctx, sent)

    WRITER.reverse(ctx, sent)

    assert _orders(shop) == before


def test_a_row_changed_twice_in_a_block_gets_what_it_held_before_the_first(shop: Shop, context: MakeContext):
    _ready(shop, ORDER_1002)
    before = _orders(shop)
    ctx = context(shop.settings())
    pieces = [
        Change(f"{order}#{piece}", "upsert", str(order), {"order_id": order, "total": piece}, f"{order}-{piece}")
        for order in (1002, 1003)
        for piece in (0, 1)
    ]
    WRITER.write(ctx, block(*pieces))

    WRITER.reverse(ctx, block(*pieces))

    assert _orders(shop) == before


@pytest.mark.parametrize("deletes", ["apply", "soft"])
def test_a_deleted_row_is_put_back_as_it_was(shop: Shop, context: MakeContext, deletes: Deletes):
    _ready(shop, ORDER_1002)
    before = _orders(shop)
    writer = TableWriter("upsert", table="order_copy", key="order_id", deletes=deletes)
    ctx = context(shop.settings())
    writer.write(ctx, block(delete("1002")))
    assert _orders(shop) != before

    writer.reverse(ctx, block(delete("1002")))

    assert _orders(shop) == before


def test_a_column_added_since_keeps_its_value_and_one_dropped_is_left_out(shop: Shop, context: MakeContext):
    _ready(shop, ORDER_1002)
    ctx = context(shop.settings())
    sent = block(upsert({"order_id": 1002, "total": 60}))
    WRITER.write(ctx, sent)
    shop.execute("ALTER TABLE order_copy DROP COLUMN store")
    shop.execute("ALTER TABLE order_copy ADD COLUMN note VARCHAR DEFAULT 'kept'")

    WRITER.reverse(ctx, sent)

    assert shop.rows("SELECT total, note FROM order_copy") == [{"total": Decimal("50.10"), "note": "kept"}]


@pytest.mark.parametrize("written_since", [True, False])  # a later write removes the record; without one it is there
def test_a_delivery_31_days_old_cannot_be_reversed(shop: Shop, context: MakeContext, written_since: bool):
    _ready(shop, ORDER_1002)
    sent = block(upsert({"order_id": 1002, "total": 60}))
    WRITER.write(context(shop.settings()), sent)
    later = context(shop.settings(), ControlledClock(NOW + timedelta(days=31)))
    if written_since:
        WRITER.write(later, block(delivery="delivery-2"))

    with pytest.raises(Fail, match="^the record of changes no longer holds delivery delivery-1$"):
        WRITER.reverse(later, sent)

    assert shop.rows("SELECT total FROM order_copy") == [{"total": Decimal(60)}]


@pytest.mark.parametrize("written_since", [True, False])  # a later write removes the record; without one it is there
def test_a_slice_emptied_31_days_ago_cannot_be_reversed(shop: Shop, context: MakeContext, written_since: bool):
    _ready(shop, ORDER_1002)
    sent = block(kind="complete", partition=NORTH)
    REPLACER.write(context(shop.settings()), sent)
    later = context(shop.settings(), ControlledClock(NOW + timedelta(days=31)))
    if written_since:
        WRITER.write(later, block(delivery="delivery-2"))

    with pytest.raises(Fail, match="^the record of changes no longer holds delivery delivery-1$"):
        REPLACER.reverse(later, sent)

    assert _orders(shop) == []


def test_a_row_put_back_after_its_return_is_marked_deleted_again(shop: Shop, context: MakeContext):
    _ready(shop, "INSERT INTO order_copy (order_id, total, deleted_at) VALUES (1002, 50, '2026-12-01 09:00:00+00')")
    ctx = context(shop.settings())
    marking = TableWriter("upsert", table="order_copy", key="order_id", deletes="soft")
    sent = block(upsert({"order_id": 1002, "total": 60}))
    marking.write(ctx, sent)

    marking.reverse(ctx, sent)

    assert shop.rows("SELECT total, deleted_at FROM order_copy") == [
        {"total": Decimal(50), "deleted_at": datetime(2026, 12, 1, 9, tzinfo=UTC)}
    ]


def test_a_reverse_the_table_no_longer_takes_fails_changing_nothing(shop: Shop, context: MakeContext):
    _ready(shop, ORDER_1002)
    ctx = context(shop.settings())
    sent = block(delete("1002"), upsert({"order_id": 1003, "store": "south"}))
    WRITER.write(ctx, sent)
    shop.execute("CREATE UNIQUE INDEX stores ON order_copy (store)")
    shop.execute("INSERT INTO order_copy (order_id, store) VALUES (1009, 'north')")
    before = _orders(shop)

    with pytest.raises(Fail, match="^the table order_copy: Duplicate key … violates"):
        WRITER.reverse(ctx, sent)

    assert _orders(shop) == before


def test_blocks_past_30_days_are_removed_whole_the_oldest_first_two_a_write(shop: Shop, context: MakeContext):
    _ready(shop)
    for day in range(3):
        clock = ControlledClock(NOW + timedelta(days=day))
        change = upsert({"order_id": day}, delivery=f"delivery-{day}")
        WRITER.write(context(shop.settings(), clock), block(change, delivery=f"delivery-{day}"))

    WRITER.write(context(shop.settings(), ControlledClock(NOW + timedelta(days=40))), block(delivery="delivery-9"))

    left = shop.rows("SELECT delivery_id, count(*) AS records FROM fcon_change GROUP BY ALL ORDER BY ALL")
    assert left == [{"delivery_id": "delivery-2", "records": 2}, {"delivery_id": "delivery-9", "records": 1}]


def test_a_block_with_nothing_to_undo_reverses_nothing(shop: Shop, context: MakeContext):
    _ready(shop)

    assert WRITER.reverse(context(shop.settings()), block()) == Outcomes()


def test_a_change_written_is_found_applied_and_one_never_written_is_not(shop: Shop, context: MakeContext):
    _ready(shop)
    ctx = context(shop.settings())
    WRITER.write(ctx, block(upsert({"order_id": 1001})))

    assert WRITER.find(ctx, upsert({"order_id": 1001})) == Outcome("applied")
    assert WRITER.find(ctx, upsert({"order_id": 1002})) is None


NORTHS = "INSERT INTO order_copy (order_id, total, store) VALUES (1001, 10, 'north'), (1003, 30, 'north')"


def test_a_replaced_slice_is_put_back_as_it_was(shop: Shop, context: MakeContext):
    _ready(shop, ORDER_1002, NORTHS)
    before = _orders(shop)
    ctx = context(shop.settings())
    sent = block(
        upsert({"order_id": 1001, "total": 11, "store": "north"}),
        upsert({"order_id": 1009, "store": "north"}),
        kind="complete",
        partition=NORTH,
    )
    REPLACER.write(ctx, sent)

    REPLACER.reverse(ctx, sent)

    assert _orders(shop) == before


def test_a_slices_first_block_sent_again_is_still_put_back_as_it_was(shop: Shop, context: MakeContext):
    # The second attempt removes the rows the first added: a reverse must not take them for the slice's old ones.
    _ready(shop, NORTHS)
    before = _orders(shop)
    ctx = context(shop.settings())
    sent = block(upsert({"order_id": 1009, "store": "north"}), kind="complete", partition=NORTH)
    REPLACER.write(ctx, sent)
    REPLACER.write(ctx, sent)

    REPLACER.reverse(ctx, sent)

    assert _orders(shop) == before


@pytest.mark.parametrize("first_reversed", [0, 1])
def test_a_row_a_slice_removed_and_a_later_block_wrote_again_is_put_back(
    shop: Shop, context: MakeContext, first_reversed: int
):
    _ready(shop, NORTHS)
    before = _orders(shop)
    ctx = context(shop.settings())
    blocks = [
        block(upsert({"order_id": 1009, "store": "north"}), kind="complete", partition=NORTH),
        block(
            upsert({"order_id": 1003, "total": 33, "store": "north"}, block_no=1),
            block_no=1,
            kind="complete",
            partition=NORTH,
        ),
    ]
    for each in blocks:
        REPLACER.write(ctx, each)

    REPLACER.reverse(ctx, blocks[first_reversed])
    REPLACER.reverse(ctx, blocks[1 - first_reversed])

    assert _orders(shop) == before


def test_a_row_keyed_by_a_time_is_put_back_whatever_its_offset(shop: Shop, context: MakeContext):
    shop.create_change_table()
    shop.execute("CREATE TABLE visits (at_door TIMESTAMPTZ, guests INTEGER)")
    shop.execute("INSERT INTO visits VALUES ('2026-12-20 10:00:00+00', 2)")
    writer = TableWriter("upsert", table="visits", key="at_door")
    ctx = context(shop.settings())
    sent = block(upsert({"at_door": datetime.fromisoformat("2026-12-20T15:30:00+05:30"), "guests": 5}, key="at_door"))
    writer.write(ctx, sent)
    assert shop.rows("SELECT guests FROM visits") == [{"guests": 5}]

    writer.reverse(ctx, sent)

    assert shop.rows("SELECT guests FROM visits") == [{"guests": 2}]


LOG = Appender("append", table="order_log", key="order_id")


def test_a_reversed_append_removes_as_many_of_the_same_rows_as_it_added(shop: Shop, context: MakeContext):
    _ready(shop, "CREATE TABLE order_log (order_id INTEGER, total DECIMAL(10, 2), logged_at TIMESTAMPTZ DEFAULT now())")
    shop.execute("INSERT INTO order_log VALUES (1002, 60, NULL), (1002, 50, NULL)")
    ctx = context(shop.settings())
    pieces = [Change(f"1002#{n}", "upsert", "1002", {"order_id": 1002, "total": 60}, f"key-{n}") for n in (0, 1)]
    other = upsert({"order_id": 1003})
    LOG.write(ctx, block(*pieces, other))
    assert len(shop.rows("FROM order_log")) == 5

    LOG.reverse(ctx, block(*pieces, other))

    left = shop.rows("SELECT order_id, total FROM order_log ORDER BY total")
    assert left == [{"order_id": 1002, "total": Decimal(50)}, {"order_id": 1002, "total": Decimal(60)}]


def test_a_reversed_append_leaves_a_row_that_only_looks_like_the_one_it_added(shop: Shop, context: MakeContext):
    _ready(shop, "CREATE TABLE order_log (order_id INTEGER, total DECIMAL(10, 2), note VARCHAR DEFAULT 'sent')")
    shop.execute("INSERT INTO order_log VALUES (1002, 60, 'by hand')")
    ctx = context(shop.settings())
    sent = block(upsert({"order_id": 1002, "total": 60}))
    LOG.write(ctx, sent)

    LOG.reverse(ctx, sent)

    assert shop.rows("SELECT note FROM order_log") == [{"note": "by hand"}]


def test_old_blocks_that_cannot_be_removed_now_are_logged_and_the_rows_stay_written(
    shop: Shop, context: MakeContext, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    # On MotherDuck two workers may remove the same blocks at once: DuckDB refuses one.
    def refused(_: object) -> None:
        raise duckdb.TransactionException("TransactionContext Error: Conflict on tuple deletion!")

    _ready(shop)
    monkeypatch.setattr(change_table, "prune", refused)
    sent = block(upsert({"order_id": 1001}))

    assert WRITER.write(context(shop.settings()), sent) == Outcomes.all_applied(sent)
    assert [each["order_id"] for each in _orders(shop)] == [1001]
    assert caplog.messages == ["the record of changes main.fcon_change keeps old blocks: Conflict on tuple deletion!"]


@pytest.mark.parametrize("deletes", ["apply", "soft"])
def test_a_row_added_by_a_block_sent_twice_is_removed_though_the_block_first_deletes_its_key(
    shop: Shop, context: MakeContext, deletes: Deletes
):
    _ready(shop)
    writer = TableWriter("upsert", table="order_copy", key="order_id", deletes=deletes)
    sent = block(delete("1006"), replace(upsert({"order_id": 1006}), change_id="1006#1", idem_key="d:0:1006#1"))
    writer.write(context(shop.settings()), sent)
    writer.write(context(shop.settings(), ControlledClock(NOW + timedelta(minutes=1))), sent)

    writer.reverse(context(shop.settings()), sent)

    assert _orders(shop) == []


def test_a_row_another_table_refers_to_is_put_back(shop: Shop, context: MakeContext):
    shop.create_change_table()
    shop.execute(
        "CREATE TABLE order_copy (order_id INTEGER PRIMARY KEY, code VARCHAR UNIQUE, total INTEGER, tags INTEGER[])"
    )
    shop.execute("CREATE TABLE lines (order_id INTEGER REFERENCES order_copy (order_id))")
    shop.execute("INSERT INTO order_copy VALUES (1002, 'a', 50, [1]); INSERT INTO lines VALUES (1002)")
    before = shop.rows("FROM order_copy")
    ctx, sent = context(shop.settings()), block(upsert({"order_id": 1002, "code": "a", "total": 60, "tags": [1]}))

    assert WRITER.write(ctx, sent) == Outcomes.all_applied(sent)
    WRITER.reverse(ctx, sent)

    assert shop.rows("FROM order_copy") == before


def test_an_append_to_a_table_that_lost_a_column_since_is_not_reversed(shop: Shop, context: MakeContext):
    _ready(shop, "CREATE TABLE order_log (order_id INTEGER, total DECIMAL(10, 2))")
    ctx = context(shop.settings())
    sent = block(upsert({"order_id": 1002, "total": 60}))
    LOG.write(ctx, sent)
    shop.execute("ALTER TABLE order_log DROP COLUMN total")

    with pytest.raises(Fail, match="no longer has every column the delivery wrote"):
        LOG.reverse(ctx, sent)

    assert shop.rows("FROM order_log") == [{"order_id": 1002}]


def test_an_append_to_a_table_with_a_column_named_rowid_is_not_reversed(shop: Shop, context: MakeContext):
    _ready(shop, "CREATE TABLE order_log (rowid INTEGER, order_id INTEGER, total DECIMAL(10, 2))")
    shop.execute("INSERT INTO order_log VALUES (0, 1001, 10)")
    ctx = context(shop.settings())
    sent = block(upsert({"order_id": 1002, "total": 60, "rowid": 0}))
    LOG.write(ctx, sent)

    with pytest.raises(Fail, match="has a column named rowid"):
        LOG.reverse(ctx, sent)

    assert len(shop.rows("FROM order_log")) == 2


def test_the_time_of_a_change_is_the_deliverys(shop: Shop, context: MakeContext):
    _ready(shop)

    WRITER.write(context(shop.settings()), block())

    assert shop.rows("SELECT written_at FROM fcon_change") == [{"written_at": datetime(2026, 12, 26, 9, tzinfo=UTC)}]
