"""The changes kept while they wait for approval, as they would be sent (approval-gate, design decision 3; ADR 0049).

Kept in blocks of their own, set-based and never audited, and gone once nothing needs them. Which
changes are kept, and what then happens to them, is tested with the holds and the gate.
"""

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from server_kit import Ledger, an_order

from fcon_server.data.blocks import BlockFormatError
from fcon_server.delivery import kept
from fcon_server.delivery.kept import KeptChange, decode_kept, encode_kept

PRICED = KeptChange(
    change_id="1001#0",
    key="1001",
    op="upsert",
    sent_key="I-1001",
    record={"item": 1001, "price": Decimal("200.00")},
    commit_number=7,
    block_number=3,
    row_index=12,
    version_id=uuid4(),
    current={"item": 1001, "price": Decimal("100.00"), "unit": "pc"},
    known_from="destination",
    rule="price-moves",
    line="price moves over 30%",
    why="price moves from 100.00 to 200.00, more than 30%",
)


def test_a_kept_change_reads_back_as_it_would_be_sent():
    assert decode_kept(encode_kept([PRICED])) == [PRICED]


@pytest.mark.parametrize("cross_referenced", [True, False, None])
def test_whether_the_route_holds_a_cross_reference_is_kept_so_a_kind_counted_again_is_the_same(
    cross_referenced: bool | None,
):
    new = replace(PRICED, cross_referenced=cross_referenced)

    [again] = decode_kept(encode_kept([new]))

    assert (again.cross_referenced, again.kind) == (cross_referenced, new.kind)


def test_a_field_one_change_lacks_stays_absent_beside_one_that_has_it():
    without = replace(PRICED, change_id="1002#0", key="1002", record={"item": 1002}, current=None)

    assert [each.record for each in decode_kept(encode_kept([PRICED, without]))] == [PRICED.record, {"item": 1002}]


def test_a_field_sent_empty_is_not_one_left_out():
    emptied = replace(PRICED, record={"item": 1001, "price": None})

    assert decode_kept(encode_kept([emptied]))[0].record == {"item": 1001, "price": None}


def test_a_delete_of_a_record_nobody_can_say_more_of_is_kept():
    delete = KeptChange("1001#0", "1001", "delete", "1001", None, 7, 0, 0)

    assert decode_kept(encode_kept([delete])) == [delete]


def test_a_block_of_another_format_is_refused():
    with pytest.raises(BlockFormatError):
        decode_kept(b"PAR1")


@pytest.mark.parametrize(
    "values",
    [
        [Decimal("1.00"), Decimal("2.5")],
        [0.1, 1e300],
        [1, "1", None],
        [2**70, -1],
        [True, False],
        [date(2026, 12, 23), None],
        [datetime(2026, 12, 23, 9, 30, tzinfo=UTC), date(2026, 12, 23)],
        [{"net": Decimal("1.50"), "tax": [0.5]}, []],
    ],
    ids=["decimals", "floats", "mixed", "large", "booleans", "dates", "times", "nested"],
)
def test_values_read_back_with_their_types(values: list[object]):
    changes = [replace(PRICED, record={"price": value}, current={"price": value}) for value in values]

    read = [(each.record or {})["price"] for each in decode_kept(encode_kept(changes))]

    assert (read, [type(value) for value in read]) == (values, [type(value) for value in values])


@dataclass(frozen=True)
class Count:
    count: int


@pytest.mark.database
class TestInTheDatabase:
    def test_a_deliverys_blocks_are_read_in_the_order_they_would_be_sent(self, warehouse: Ledger):
        delivery_id = warehouse.seal(an_order(1001))
        later = replace(PRICED, change_id="1002#0")
        warehouse.run(lambda tx: kept.keep(tx, delivery_id, [(1, [later]), (0, [PRICED])]))

        found = warehouse.run(lambda tx: kept.of_whole_delivery(tx, delivery_id))

        assert [(block.number, block.changes) for block in found] == [(0, [PRICED]), (1, [later])]

    def test_one_block_of_a_whole_delivery_is_read_alone(self, warehouse: Ledger):
        delivery_id = warehouse.seal(an_order(1001))
        later = replace(PRICED, change_id="1002#0")
        warehouse.run(lambda tx: kept.keep(tx, delivery_id, [(0, [PRICED]), (1, [later])]))

        found = warehouse.run(lambda tx: kept.of_whole_delivery(tx, delivery_id, 1))

        assert [block.changes for block in found] == [[later]]

    def test_the_audit_log_never_holds_a_kept_change(self, warehouse: Ledger):
        delivery_id = warehouse.seal(an_order(1001))
        warehouse.run(lambda tx: kept.keep(tx, delivery_id, [(0, [PRICED])]))

        found = warehouse.run(
            lambda tx: tx.fetch_one(
                Count,
                "SELECT count(*) AS count FROM fcon.audit"
                " WHERE tenant_id = %(tenant_id)s AND table_name = 'fcon.kept_change_block'",
            )
        )

        assert found == Count(0)

    def test_blocks_are_read_by_their_ids(self, warehouse: Ledger):
        delivery_id = warehouse.seal(an_order(1001))
        [block_id] = warehouse.run(lambda tx: kept.keep(tx, delivery_id, [(0, [PRICED])]))

        assert warehouse.run(lambda tx: kept.read(tx, [block_id])) == {block_id: [PRICED]}

    def test_none_kept_for_an_empty_list_of_blocks(self, warehouse: Ledger):
        delivery_id = warehouse.seal(an_order(1001))

        assert warehouse.run(lambda tx: kept.keep(tx, delivery_id, [])) == []
