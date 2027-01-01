"""What a table has now for a block's changes, as the connector's writers say it (approval-gate, decision 6).

Read by key in one query, changing and locking nothing, its values as they compare with what a
route sends. The connector kit's own check runs against each way a delete is written.
"""

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

import psycopg
import pytest

from fcon_connector_postgres.writing import Appender, SliceReplacer, TableWriter
from fcon_sdk.changes import Change, Fail, Record, Retry
from fcon_sdk.connectors import Deletes, implements
from fcon_sdk.testing import check_current

from .conftest import MakeContext, Shop, delete, upsert

pytestmark = pytest.mark.database

PRICE = "CREATE TABLE price (item integer PRIMARY KEY, amount numeric(12, 2), unit text, deleted_at timestamptz)"
AT_100 = "INSERT INTO price VALUES (1001, 100.00, 'pc')"


def _writer(shop: Shop, table: str = "price", key: str = "item", deletes: Deletes = "apply") -> TableWriter:
    return TableWriter("tills", table=shop.table(table), key=key, deletes=deletes)


def _price(item: object, amount: object = Decimal("200.00")) -> Change:
    return upsert({"item": item, "amount": amount}, key="item")


@pytest.mark.parametrize("deletes", ["apply", "soft", "skip"])
def test_the_connector_kits_check_passes(shop: Shop, context: MakeContext, deletes: Deletes):
    shop.create_change_table()
    shop.execute(
        "CREATE TABLE product (item integer PRIMARY KEY, amount numeric(12, 2), weight double precision, unit text,"
        " ref uuid, sold_on date, sent_on date, changed_at timestamptz, local_at timestamp, sizes jsonb, is_new boolean,"
        " deleted_at timestamptz)"
    )
    product: Record = {
        "item": 1001,
        "amount": Decimal("100.10"),
        "weight": 0.1,
        "unit": "pc",
        "ref": "6f0c1c1e-52a5-4d6e-9d2b-0c1b8c1f3a10",
        "sold_on": date(2026, 10, 18),
        "sent_on": "2026-10-19",
        "changed_at": datetime(2026, 10, 18, 9, 30, tzinfo=UTC),
        "local_at": datetime(2026, 10, 18, 9, 30, tzinfo=UTC),
        "sizes": {"wide": 1.5, "all": [1, 2]},
        "is_new": True,
    }
    products = [product, {**dict.fromkeys(product), "item": 1002}]

    check_current(
        _writer(shop, "product", deletes=deletes),
        products,
        lambda: shop.rows("SELECT * FROM product"),
        key="item",
        ctx=context(shop.settings()),
    )


def test_a_number_is_given_exactly_with_its_places(shop: Shop, context: MakeContext):
    shop.execute("CREATE TABLE price (item integer PRIMARY KEY, amount numeric)")
    shop.execute("INSERT INTO price VALUES (1001, 12345678901234567890.10)")

    now = _writer(shop).current(context(shop.settings()), [_price(1001)])

    assert str((now["1001#0"] or {})["amount"]) == "12345678901234567890.10"


def test_only_the_fields_a_change_sends_are_given(shop: Shop, context: MakeContext):
    shop.execute(PRICE)
    shop.execute(AT_100)

    now = _writer(shop).current(context(shop.settings()), [_price(1001)])

    assert now == {"1001#0": {"item": 1001, "amount": Decimal("100.00")}}


def test_a_delete_is_given_the_fields_it_carries(shop: Shop, context: MakeContext):
    shop.execute(PRICE)
    shop.execute(AT_100)
    last_content: Record = {"item": 1001, "amount": Decimal("90.00"), "source_only": "x"}
    carrying = Change("1001#0", "delete", "1001", last_content, "k")

    now = _writer(shop).current(context(shop.settings()), [carrying])

    assert now == {"1001#0": {"item": 1001, "amount": Decimal("100.00")}}


def test_a_delete_that_carries_nothing_is_given_its_rows_key(shop: Shop, context: MakeContext):
    shop.execute(PRICE)
    shop.execute(AT_100)

    now = _writer(shop).current(context(shop.settings()), [delete("1001"), delete("1002")])

    assert now == {"1001#0": {"item": 1001}, "1002#0": None}


@pytest.mark.parametrize(("deletes", "is_there"), [("soft", False), ("apply", True)])
def test_a_marked_row_is_not_there_only_when_the_flow_marks_deleted_rows(
    shop: Shop, context: MakeContext, deletes: Deletes, is_there: bool
):
    shop.execute(PRICE)
    shop.execute("INSERT INTO price VALUES (1001, 100.00, 'pc', '2026-10-18')")

    now = _writer(shop, deletes=deletes).current(context(shop.settings()), [_price(1001)])

    assert (now["1001#0"] is not None) == is_there


def test_a_key_its_column_cannot_hold_is_not_there_while_the_others_are_read(shop: Shop, context: MakeContext):
    shop.execute(PRICE)
    shop.execute("INSERT INTO price VALUES (1001, 100.00), (1002, 20.00), (1003, 30.00)")
    changes = [_price(1001), _price("no-number"), _price(1002), _price("99999999999"), _price(1003)]

    now = _writer(shop).current(context(shop.settings()), changes)

    assert {each: record and record["amount"] for each, record in now.items()} == {
        "1001#0": Decimal("100.00"),
        "no-number#0": None,
        "1002#0": Decimal("20.00"),
        "99999999999#0": None,
        "1003#0": Decimal("30.00"),
    }


@pytest.mark.parametrize(
    ("column", "key"),
    [("char(6)", "AB-1"), ("varchar(4)", "AB-1"), ("numeric(6, 2)", Decimal("7.50")), ("date", "2026-10-18")],
    ids=["char", "varchar", "numeric", "date"],
)
def test_a_key_of_any_type_finds_its_row(shop: Shop, context: MakeContext, column: str, key: object):
    shop.execute(f"CREATE TABLE price (item {column} PRIMARY KEY, amount numeric)")
    shop.execute("INSERT INTO price VALUES (%s, 100)", (key,))

    now = _writer(shop).current(context(shop.settings()), [_price(key)])

    assert (now[f"{key}#0"] or {})["amount"] == Decimal(100)


@pytest.mark.parametrize(
    ("made", "column"),
    [
        ("CREATE TYPE size AS ENUM ('small', 'large')", "size"),
        ("CREATE DOMAIN document AS jsonb", "document"),
    ],
    ids=["enum", "domain over jsonb"],
)
def test_a_key_of_a_type_made_in_the_database_finds_its_row(shop: Shop, context: MakeContext, made: str, column: str):
    """The approval gate asks Postgres to cast each key, whatever the column's type: only a fetch is pickier."""
    shop.execute(made)
    shop.execute(f"CREATE TABLE price (item {column} PRIMARY KEY, amount numeric)")
    key = "large" if column == "size" else "7"
    shop.execute("INSERT INTO price VALUES (%s, 100)", (key,))

    now = _writer(shop).current(context(shop.settings()), [_price(key)])

    assert (now[f"{key}#0"] or {})["amount"] == Decimal(100)


def test_a_key_longer_than_its_column_is_not_taken_for_a_shorter_one(shop: Shop, context: MakeContext):
    shop.execute("CREATE TABLE price (item varchar(4) PRIMARY KEY, amount numeric)")
    shop.execute("INSERT INTO price VALUES ('AB-1', 100)")

    assert _writer(shop).current(context(shop.settings()), [_price("AB-12")]) == {"AB-12#0": None}


def test_a_date_python_cannot_hold_is_given_as_postgres_spells_it(shop: Shop, context: MakeContext):
    shop.execute("CREATE TABLE price (item integer PRIMARY KEY, until date, seen timestamp, changed timestamptz)")
    shop.execute("INSERT INTO price VALUES (1001, 'infinity', '-infinity', 'infinity')")
    change = upsert({"item": 1001, "until": "infinity", "seen": None, "changed": None}, key="item")

    now = _writer(shop).current(context(shop.settings()), [change])

    assert now == {"1001#0": {"item": 1001, "until": "infinity", "seen": "-infinity", "changed": "infinity"}}


def test_a_value_of_another_type_is_given_as_its_text(shop: Shop, context: MakeContext):
    ref = "6f0c1c1e-52a5-4d6e-9d2b-0c1b8c1f3a10"
    shop.execute("CREATE TABLE price (item uuid PRIMARY KEY, amount numeric)")
    shop.execute("INSERT INTO price VALUES (%s, 100)", (UUID(ref),))

    now = _writer(shop).current(context(shop.settings()), [_price(ref)])

    assert (now[f"{ref}#0"] or {})["item"] == ref


def test_a_row_another_session_holds_is_read_without_waiting(shop: Shop, context: MakeContext):
    shop.execute(PRICE)
    shop.execute(AT_100)
    with psycopg.connect(shop.url) as other:
        other.execute(f"SELECT 1 FROM {shop.table('price')} FOR UPDATE".encode())  # noqa: S608  # the test's own table

        now = _writer(shop).current(context(shop.settings()), [_price(1001)])

    assert now["1001#0"] is not None


def test_reading_a_table_that_would_change_something_is_refused(shop: Shop, context: MakeContext):
    shop.execute("CREATE SEQUENCE reads")
    shop.execute("CREATE VIEW price AS SELECT 1001 AS item, nextval('reads') AS amount")

    with pytest.raises(Fail, match="read-only transaction"):
        _writer(shop).current(context(shop.settings()), [_price(1001)])


def test_no_changes_have_nothing_there(shop: Shop, context: MakeContext):
    shop.execute(PRICE)

    assert _writer(shop).current(context(shop.settings()), []) == {}


def test_a_database_that_cannot_be_reached_is_asked_again(shop: Shop, context: MakeContext):
    with pytest.raises(Retry, match="could not be reached"):
        _writer(shop).current(context(shop.settings(port="1")), [_price(1001)])


def test_a_table_replaced_by_the_slice_is_read_by_key_too(shop: Shop, context: MakeContext):
    shop.execute(PRICE)
    shop.execute(AT_100)
    replacer = SliceReplacer("tills", table=shop.table("price"), key="item")

    now = replacer.current(context(shop.settings()), [_price(1001), _price(1002)])

    # Every column: a replacement clears the ones it doesn't send, so an approval is checked against them too.
    assert now == {
        "1001#0": {"item": 1001, "amount": Decimal("100.00"), "unit": "pc", "deleted_at": None},
        "1002#0": None,
    }


def test_a_table_appended_to_says_nothing_of_its_records(shop: Shop):
    assert not implements(Appender("log", table=shop.table("price"), key="item"), "current")
