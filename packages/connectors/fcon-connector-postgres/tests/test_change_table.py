"""The record of changes: written with each block, found by a change's key, a delivery reversed for 30 days (ADR 0042; design 7).

Spec: postgres-connector, "A delivery written to Postgres can be reversed for 30 days". The shop's
table `order_copy` is keyed by `order_id`; `order_log` is appended to.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import psycopg
import pytest
from psycopg import sql

from fcon_connector_postgres import change_table
from fcon_connector_postgres.writing import Appender, SliceReplacer, TableWriter
from fcon_sdk.changes import Fail, Outcome, Outcomes
from fcon_sdk.engine.clock import ControlledClock
from fcon_sdk.values import Partition

from .conftest import NOW, MakeContext, MakeRole, Shop, block, delete, upsert

pytestmark = pytest.mark.database

ORDER_COPY = "CREATE TABLE order_copy (order_id int PRIMARY KEY, total numeric, store text, deleted_at timestamptz)"


def _ready(shop: Shop, *statements: str) -> None:
    shop.create_change_table()
    for statement in (ORDER_COPY, *statements):
        shop.execute(statement)


def _orders(shop: Shop, table: str = "order_copy") -> list[tuple[object, object]]:
    return [(row["order_id"], row["total"]) for row in shop.rows(f"SELECT * FROM {table} ORDER BY order_id, total")]  # noqa: S608


def _writer(shop: Shop) -> TableWriter:
    return TableWriter("upsert", table=shop.table("order_copy"), key="order_id")


CHANGED = block(upsert({"order_id": 1002, "total": 60}), upsert({"order_id": 1003, "total": 70}))


def test_order_1002_gets_its_total_of_50_back(shop: Shop, context: MakeContext):
    _ready(shop, "INSERT INTO order_copy VALUES (1002, 50)")
    _writer(shop).write(context(shop.settings()), CHANGED)

    outcomes = _writer(shop).reverse(context(shop.settings()), CHANGED)

    assert (outcomes, _orders(shop)) == (Outcomes.all_applied(CHANGED), [(1002, Decimal(50))])


def test_a_total_of_many_places_is_put_back_exactly(shop: Shop, context: MakeContext):
    _ready(shop, "INSERT INTO order_copy VALUES (1002, 1234567890123456.78)")
    _writer(shop).write(context(shop.settings()), CHANGED)

    _writer(shop).reverse(context(shop.settings()), CHANGED)

    assert _orders(shop) == [(1002, Decimal("1234567890123456.78"))]


def test_a_reverse_sent_again_changes_nothing_twice(shop: Shop, context: MakeContext):
    _ready(shop, "INSERT INTO order_copy VALUES (1002, 50)")
    _writer(shop).write(context(shop.settings()), CHANGED)
    _writer(shop).reverse(context(shop.settings()), CHANGED)
    shop.execute("UPDATE order_copy SET total = 55")

    _writer(shop).reverse(context(shop.settings()), CHANGED)

    assert _orders(shop) == [(1002, Decimal(55))]


def test_a_block_sent_again_keeps_the_row_as_it_was_before_the_first(shop: Shop, context: MakeContext):
    _ready(shop, "INSERT INTO order_copy VALUES (1002, 50)")
    _writer(shop).write(context(shop.settings()), CHANGED)
    _writer(shop).write(context(shop.settings()), CHANGED)

    _writer(shop).reverse(context(shop.settings()), CHANGED)

    assert _orders(shop) == [(1002, Decimal(50))]


@pytest.mark.parametrize("deletes", ["apply", "soft"])
def test_a_deleted_row_is_put_back_as_it_was(shop: Shop, context: MakeContext, deletes: str):
    _ready(shop, "INSERT INTO order_copy VALUES (1002, 50, 'north')")
    writer = TableWriter("upsert", table=shop.table("order_copy"), key="order_id", deletes=deletes)  # pyright: ignore[reportArgumentType]
    deleted = block(delete("1002"))
    writer.write(context(shop.settings()), deleted)

    writer.reverse(context(shop.settings()), deleted)

    assert shop.rows("SELECT * FROM order_copy") == [
        {"order_id": 1002, "total": Decimal(50), "store": "north", "deleted_at": None}
    ]


def test_a_delivery_31_days_old_cannot_be_reversed(shop: Shop, context: MakeContext):
    _ready(shop, "INSERT INTO order_copy VALUES (1002, 50)", "CREATE TABLE other (order_id int PRIMARY KEY)")
    clock = ControlledClock(NOW)
    _writer(shop).write(context(shop.settings(), clock), CHANGED)
    clock.advance(timedelta(days=31))
    later = TableWriter("upsert", table=shop.table("other"), key="order_id")
    later.write(context(shop.settings(), clock), block(upsert({"order_id": 1}), delivery="delivery-2"))

    with pytest.raises(Fail, match="the record of changes no longer holds delivery delivery-1"):
        _writer(shop).reverse(context(shop.settings(), clock), CHANGED)

    assert _orders(shop) == [(1002, Decimal(60)), (1003, Decimal(70))]


# How the emptied slice's record is gone, or not yet: a later write prunes it, the reverse's own
# prune does, or no prune has reached it yet (more old blocks than a prune removes).
@pytest.mark.parametrize("pruned_by", ["later write", "reverse", "none yet"])
def test_a_slice_emptied_31_days_ago_cannot_be_reversed(
    shop: Shop, context: MakeContext, monkeypatch: pytest.MonkeyPatch, pruned_by: str
):
    _ready(shop, SLICED, "CREATE TABLE other (order_id int PRIMARY KEY)")
    clock = ControlledClock(NOW)
    replacer = SliceReplacer("replace_slice", table=shop.table("order_copy"), key="order_id")
    emptied = block(kind="complete", partition=NORTH)
    replacer.write(context(shop.settings(), clock), emptied)
    clock.advance(timedelta(days=31))
    if pruned_by == "later write":
        later = TableWriter("upsert", table=shop.table("other"), key="order_id")
        later.write(context(shop.settings(), clock), block(upsert({"order_id": 1}), delivery="delivery-2"))
    if pruned_by == "none yet":
        monkeypatch.setattr(change_table, "PRUNED_PER_BLOCK", 0)

    with pytest.raises(Fail, match="^the record of changes no longer holds delivery delivery-1$"):
        replacer.reverse(context(shop.settings(), clock), emptied)

    assert _orders(shop) == [(2001, Decimal(40))]


def test_a_row_put_back_after_its_return_is_marked_deleted_again(shop: Shop, context: MakeContext):
    _ready(shop, "INSERT INTO order_copy VALUES (1002, 50, 'north', '2026-12-01 09:00:00+00')")
    writer = TableWriter("upsert", table=shop.table("order_copy"), key="order_id", deletes="soft")
    returned = block(upsert({"order_id": 1002, "total": 60}))
    writer.write(context(shop.settings()), returned)

    writer.reverse(context(shop.settings()), returned)

    assert shop.rows("SELECT total, deleted_at FROM order_copy") == [
        {"total": Decimal(50), "deleted_at": datetime(2026, 12, 1, 9, tzinfo=UTC)}
    ]


def test_a_block_with_nothing_to_undo_reverses_nothing(shop: Shop, context: MakeContext):
    _ready(shop)

    assert _writer(shop).reverse(context(shop.settings()), block()) == Outcomes()


def test_a_change_written_is_found_applied(shop: Shop, context: MakeContext):
    _ready(shop)
    _writer(shop).write(context(shop.settings()), CHANGED)

    assert _writer(shop).find(context(shop.settings()), CHANGED.changes[0]) == Outcome("applied")


def test_a_change_never_written_is_not_found(shop: Shop, context: MakeContext):
    _ready(shop)

    assert _writer(shop).find(context(shop.settings()), CHANGED.changes[0]) is None


NORTH = Partition({"store": "north"})
SLICED = "INSERT INTO order_copy VALUES (1001, 10, 'north'), (1003, 30, 'north'), (2001, 40, 'south')"


def test_a_replaced_slice_is_put_back_as_it_was(shop: Shop, context: MakeContext):
    _ready(shop, SLICED)
    replacer = SliceReplacer("replace_slice", table=shop.table("order_copy"), key="order_id")
    north = [upsert({"order_id": 1001, "total": 11, "store": "north"}), upsert({"order_id": 1002, "store": "north"})]
    replaced = block(*north, kind="complete", partition=NORTH)
    replacer.write(context(shop.settings()), replaced)

    replacer.reverse(context(shop.settings()), replaced)

    assert _orders(shop) == [(1001, Decimal(10)), (1003, Decimal(30)), (2001, Decimal(40))]


def test_a_row_a_slice_removed_and_a_later_block_wrote_again_is_put_back(shop: Shop, context: MakeContext):
    _ready(shop, SLICED)
    replacer = SliceReplacer("replace_slice", table=shop.table("order_copy"), key="order_id")
    first = block(upsert({"order_id": 1002, "store": "north"}), kind="complete", partition=NORTH)
    second = block(
        upsert({"order_id": 1001, "total": 11, "store": "north"}, block_no=1),
        block_no=1,
        kind="complete",
        partition=NORTH,
    )
    for each in (first, second):
        replacer.write(context(shop.settings()), each)

    for each in (first, second):  # a reverse sends the delivery's blocks in their order
        replacer.reverse(context(shop.settings()), each)

    assert _orders(shop) == [(1001, Decimal(10)), (1003, Decimal(30)), (2001, Decimal(40))]


def test_a_row_keyed_by_a_time_a_slice_removed_and_a_later_block_wrote_again_is_put_back(
    shop: Shop, context: MakeContext
):
    _ready(
        shop,
        "CREATE TABLE taking (taken_at timestamptz PRIMARY KEY, total numeric, store text)",
        "INSERT INTO taking VALUES ('2026-12-19 10:00+00', 10, 'north'), ('2026-12-19 11:00+00', 40, 'south')",
    )
    replacer = SliceReplacer("replace_slice", table=shop.table("taking"), key="taken_at")
    taken_at = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
    again = upsert({"taken_at": taken_at, "total": 11, "store": "north"}, key="taken_at", block_no=1)
    first, second = block(kind="complete", partition=NORTH), block(again, block_no=1, kind="complete", partition=NORTH)
    for each in (first, second):
        replacer.write(context(shop.settings()), each)

    for each in (first, second):
        replacer.reverse(context(shop.settings()), each)

    assert [(row["taken_at"], row["total"]) for row in shop.rows("SELECT * FROM taking ORDER BY taken_at")] == [
        (taken_at, Decimal(10)),
        (taken_at + timedelta(hours=1), Decimal(40)),
    ]


def test_a_block_is_pruned_whole_so_its_reverse_fails_rather_than_undoing_part_of_it(
    shop: Shop, context: MakeContext, monkeypatch: pytest.MonkeyPatch
):
    _ready(shop, SLICED, "CREATE TABLE other (order_id int PRIMARY KEY)")
    monkeypatch.setattr(change_table, "PRUNED_PER_BLOCK", 1)
    clock = ControlledClock(NOW)
    replacer = SliceReplacer("replace_slice", table=shop.table("order_copy"), key="order_id")
    replaced = block(upsert({"order_id": 1001, "total": 11, "store": "north"}), kind="complete", partition=NORTH)
    replacer.write(context(shop.settings(), clock), replaced)
    clock.advance(timedelta(days=31))
    later = TableWriter("upsert", table=shop.table("other"), key="order_id")
    later.write(context(shop.settings(), clock), block(upsert({"order_id": 1}), delivery="delivery-2"))

    with pytest.raises(Fail, match="the record of changes no longer holds delivery delivery-1"):
        replacer.reverse(context(shop.settings(), clock), replaced)

    assert _orders(shop) == [(1001, Decimal(11)), (2001, Decimal(40))]


def test_a_prune_skips_a_block_another_transaction_holds_rather_than_waiting(
    shop: Shop, context: MakeContext, login_role: MakeRole
):
    _ready(shop, "CREATE TABLE other (order_id int PRIMARY KEY)")
    user, password = login_role()
    shop.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON order_copy, other, fcon_change TO {user}")
    shop.execute(f"ALTER ROLE {user} SET lock_timeout = '5s'")  # a prune that waited would fail, not hang
    clock = ControlledClock(NOW)
    _writer(shop).write(context(shop.settings(), clock), CHANGED)
    clock.advance(timedelta(days=31))
    later = TableWriter("upsert", table=shop.table("other"), key="order_id")

    with psycopg.connect(shop.url) as reversing:  # holds delivery-1's block, as a reverse does
        held = sql.SQL("SELECT 1 FROM {} WHERE delivery_id = 'delivery-1' AND op = 'written' FOR SHARE")
        reversing.execute(held.format(sql.Identifier(shop.schema, "fcon_change")))
        later.write(
            context(shop.settings(user=user, password=password), clock),
            block(upsert({"order_id": 1}), delivery="delivery-2"),
        )

    assert [row["delivery_id"] for row in shop.rows("SELECT DISTINCT delivery_id FROM fcon_change ORDER BY 1")] == [
        "delivery-1",
        "delivery-2",
    ]


ORDER_LOG = "CREATE TABLE order_log (order_id int, total numeric)"


def test_a_reversed_append_removes_only_the_row_it_added(shop: Shop, context: MakeContext):
    _ready(shop, ORDER_LOG, "INSERT INTO order_log VALUES (1002, 50)")
    appender = Appender("append", table=shop.table("order_log"), key="order_id")
    appended = block(upsert({"order_id": 1002, "total": 60}))
    appender.write(context(shop.settings()), appended)

    appender.reverse(context(shop.settings()), appended)

    assert _orders(shop, "order_log") == [(1002, Decimal(50))]


def test_the_record_of_changes_is_pruned_past_30_days_as_writes_go_on(shop: Shop, context: MakeContext):
    _ready(shop)
    clock = ControlledClock(NOW)
    _writer(shop).write(context(shop.settings(), clock), CHANGED)
    clock.advance(timedelta(days=30, seconds=1))

    _writer(shop).write(context(shop.settings(), clock), block(upsert({"order_id": 1004}), delivery="delivery-2"))

    assert [row["delivery_id"] for row in shop.rows("SELECT DISTINCT delivery_id FROM fcon_change")] == ["delivery-2"]


def test_a_delivery_whose_changes_were_already_current_is_reversed(shop: Shop, context: MakeContext):
    _ready(shop)
    gone = block(delete("1002"))
    _writer(shop).write(context(shop.settings()), gone)

    assert _writer(shop).reverse(context(shop.settings()), gone) == Outcomes.all_applied(gone)
