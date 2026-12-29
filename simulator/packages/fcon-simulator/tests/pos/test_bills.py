"""Tests of POS 1's bills, each served with its lines (light-simulator, design decision 4; task 3.3).

Spec: pos-simulator, "Bills, each with its lines", "Only the bills changed since a time".
"""

import random
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pos_calls import Program
from shop_system import Clock

from fcon_simulator.automatic import make_round
from fcon_simulator.kit import Making, Refusal, Setting, SystemState
from fcon_simulator.pos import system
from fcon_simulator.pos.kinds import BILL_LINES, BILLS
from fcon_simulator.state import Mix
from fcon_simulator.store import Store

START_TEXT = "2027-01-31T08:00:00.000000Z"  # the test clock's start, as POS 1 writes a time
NOTED = "2027-01-31T08:00:30Z"  # a time a program notes after the start


def test_a_program_reads_the_five_bills(signed_in: Program):
    answer = signed_in.get("bills")

    assert [bill["bill"] for bill in answer.json()["bills"]] == ["B-0001", "B-0002", "B-0003", "B-0004", "B-0005"]
    assert answer.json()["has_more"] is False


def test_b_0001_sold_two_masala_tea_and_a_coffee_grinder(signed_in: Program):
    bill = signed_in.get("bills/B-0001").json()

    assert bill == {
        "bill": "B-0001",
        "sold_at": bill["sold_at"],
        "currency": "INR",
        "total": "369.00",
        "changed_at": START_TEXT,
        "lines": [
            {
                "line": 1,
                "material": "TEA-001",
                "name": "Masala tea",
                "quantity": 2,
                "price": "120.00",
                "amount": "240.00",
            },
            {
                "line": 2,
                "material": "FG-1002",
                "name": "Coffee grinder",
                "quantity": 1,
                "price": "129.00",
                "amount": "129.00",
            },
        ],
    }


def test_only_b_0001_sells_masala_tea(signed_in: Program):
    bills = signed_in.get("bills").json()["bills"]

    assert [bill["bill"] for bill in bills if any(line["material"] == "TEA-001" for line in bill["lines"])] == [
        "B-0001"
    ]


def test_every_bill_is_the_sum_of_its_lines_and_under_ten_thousand(signed_in: Program):
    for bill in signed_in.get("bills").json()["bills"]:
        assert Decimal(bill["total"]) == sum(Decimal(line["amount"]) for line in bill["lines"])
        assert Decimal(bill["total"]) < 10_000


def test_the_bills_come_in_pages_of_the_size_asked(signed_in: Program):
    pages = [signed_in.get("bills", per_page="2", page=str(page)).json() for page in (1, 2, 3)]

    assert [len(page["bills"]) for page in pages] == [2, 2, 1]
    assert [page["has_more"] for page in pages] == [True, True, False]


def test_a_bill_it_does_not_serve_is_not_there(signed_in: Program):
    answer = signed_in.get("bills/B-9999")

    assert answer.status_code == 404
    assert "B-9999" in answer.json()["error"]


def add_a_bill_without_lines(pos: SystemState) -> None:
    pos.add("bills", {"bill": "B-0100", "sold_at": "2027-01-31T10:00:00Z", "currency": "INR"})


def test_a_bill_without_lines_is_not_in_the_list(signed_in: Program, pos: SystemState):
    add_a_bill_without_lines(pos)

    assert "B-0100" not in [bill["bill"] for bill in signed_in.get("bills").json()["bills"]]


def test_a_bill_without_lines_is_not_there_alone(signed_in: Program, pos: SystemState):
    add_a_bill_without_lines(pos)

    answer = signed_in.get("bills/B-0100")

    assert answer.status_code == 404
    assert "B-0100" in answer.json()["error"]


def test_a_bill_whose_only_line_moved_away_is_not_served(signed_in: Program, pos: SystemState, clock: Clock):
    clock.advance(60)
    pos.change("bill-lines", "B-0003-1", {"bill": "B-0004"})

    bills = signed_in.get("bills", changed_since=NOTED).json()["bills"]

    assert [bill["bill"] for bill in bills] == ["B-0004"]


def test_a_bill_rung_up_by_hand_is_read_with_its_line(signed_in: Program, pos: SystemState, clock: Clock):
    clock.advance(60)
    pos.add("bills", {"bill": "B-0006", "sold_at": "2027-01-31T08:01:00Z", "currency": "INR"})
    line = {"line_id": "B-0006-1", "bill": "B-0006", "line": 1, "material": "TEA-001", "name": "Masala tea"}
    pos.add("bill-lines", {**line, "quantity": 3, "price": "135.00"})

    bills = signed_in.get("bills", changed_since=NOTED).json()["bills"]

    assert [(bill["bill"], bill["total"], len(bill["lines"])) for bill in bills] == [("B-0006", "405.00", 1)]


def change_a_line(pos: SystemState) -> None:
    pos.change("bill-lines", "B-0004-1", {"quantity": 4})


def delete_a_line(pos: SystemState) -> None:
    pos.delete("bill-lines", "B-0004-1")


def add_a_line(pos: SystemState) -> None:
    line = {"line_id": "B-0004-9", "bill": "B-0004", "line": 9, "material": "TEA-002", "name": "Ginger tea"}
    pos.add("bill-lines", {**line, "quantity": 1, "price": "110.00"})


@pytest.mark.parametrize("change", [change_a_line, delete_a_line, add_a_line], ids=["changed", "deleted", "added"])
def test_a_line_changed_makes_its_bill_changed(
    signed_in: Program, pos: SystemState, clock: Clock, change: Callable[[SystemState], None]
):
    clock.advance(60)
    change(pos)

    bills = signed_in.get("bills", changed_since=NOTED).json()["bills"]

    assert [bill["bill"] for bill in bills] == ["B-0004"]
    assert bills[0]["changed_at"] == "2027-01-31T08:01:00.000000Z"


def test_a_line_moved_to_another_bill_changes_both(signed_in: Program, pos: SystemState, clock: Clock):
    clock.advance(60)
    pos.change("bill-lines", "B-0004-1", {"bill": "B-0003"})

    bills = signed_in.get("bills", changed_since=NOTED).json()["bills"]

    assert [bill["bill"] for bill in bills] == ["B-0003", "B-0004"]


def test_a_bill_whose_line_changed_comes_after_those_changed_before(signed_in: Program, pos: SystemState, clock: Clock):
    clock.advance(60)
    pos.change("bill-lines", "B-0001-1", {"quantity": 3})

    assert [bill["bill"] for bill in signed_in.get("bills").json()["bills"]][-1] == "B-0001"


def test_a_bill_deleted_forgets_when_its_lines_changed(signed_in: Program, pos: SystemState, clock: Clock):
    clock.advance(60)
    pos.change("bill-lines", "B-0002-1", {"quantity": 3})
    pos.delete("bills", "B-0002")
    clock.advance(60)
    pos.add("bills", {"bill": "B-0002", "sold_at": "2027-01-31T08:02:00Z", "currency": "INR"})

    assert signed_in.get("bills/B-0002").json()["changed_at"] == "2027-01-31T08:02:00.000000Z"


def test_a_lines_change_is_remembered_after_a_restart(clock: Clock, tmp_path: Path):
    store = Store(str(tmp_path / "state.sqlite3"))
    first = SystemState(system(), clock=clock, store=store)
    first.system.app(first)
    clock.advance(60)
    first.delete("bill-lines", "B-0004-1")

    again = SystemState(system(), clock=clock, store=store)
    program = Program(TestClient(again.system.app(again)))
    program.sign_in()

    assert [bill["bill"] for bill in program.get("bills", changed_since=NOTED).json()["bills"]] == ["B-0004"]
    store.close()


def test_a_reset_brings_the_starting_lines_back(signed_in: Program, pos: SystemState, clock: Clock):
    clock.advance(60)
    pos.delete("bill-lines", "B-0001-1")
    pos.reset()

    assert len(signed_in.get("bills/B-0001").json()["lines"]) == 2


def test_the_data_faults_apply_to_the_bills(signed_in: Program, pos: SystemState):
    pos.set_scenario("field-added", Setting(on=True))

    assert all(bill["added_field"] for bill in signed_in.get("bills").json()["bills"])


def test_a_query_value_it_cannot_use_is_a_bad_request(signed_in: Program):
    assert signed_in.get("bills", per_page="0").status_code == 400


def test_automatic_mode_makes_bills_with_lines(pos: SystemState):
    pos.set_mode("automatic", Mix(adds=1, changes=0))

    make_round(pos)

    assert "B-0006" in pos.keys("bills")
    assert len(pos.keys("bill-lines")) == 10


def test_automatic_mode_gives_each_new_bill_a_line(pos: SystemState):
    pos.set_mode("automatic", Mix(adds=1, changes=0))

    for _round in range(3):
        make_round(pos)

    lined = {str(line["bill"]) for line in pos.entries("bill-lines")}
    assert {"B-0006", "B-0007", "B-0008"} <= lined


def making(bills: tuple[str, ...], lines: tuple[str, ...], moved: dict[str, str] | None = None) -> Making:
    """What POS 1's line maker sees: the bills and the bill lines held, each line on the bill its key names or `moved` gives."""
    entries = tuple(
        {"line_id": key, "bill": (moved or {}).get(key, key.rpartition("-")[0]), "line": int(key.rpartition("-")[2])}
        for key in lines
    )
    return Making(date(2027, 1, 31), {"bills": bills, "bill-lines": lines}, {"bill-lines": entries})


def test_a_made_bill_is_numbered_past_a_deleted_bill_whose_lines_remain():
    bill = BILLS.make(random.Random(1), 1, (), making(("B-0001", "B-0002"), ("B-0001-1", "B-0003-1")))

    assert bill["bill"] == "B-0004"


def test_a_made_line_goes_on_the_newest_bill_without_lines():
    line = BILL_LINES.make(random.Random(1), 1, (), making(("B-0001", "B-0002", "B-0003"), ("B-0002-1",)))

    assert (line["bill"], line["line_id"]) == ("B-0003", "B-0003-1")


def test_a_made_line_goes_on_the_newest_bill_whose_lines_all_moved_away():
    held = making(("B-0001", "B-0002", "B-0003"), ("B-0002-1", "B-0003-1"), moved={"B-0003-1": "B-0002"})

    line = BILL_LINES.make(random.Random(1), 1, (), held)

    assert (line["bill"], line["line_id"], line["line"]) == ("B-0003", "B-0003-2", 2)


def test_a_made_line_goes_on_a_bill_drawn_at_random_when_every_bill_has_lines():
    held = making(("B-0001", "B-0002"), ("B-0001-1", "B-0002-1"))

    drawn = {BILL_LINES.make(random.Random(seed), 1, (), held)["bill"] for seed in range(20)}

    assert drawn == {"B-0001", "B-0002"}


def test_automatic_mode_numbers_the_first_bill_when_none_is_held(pos: SystemState):
    for kind in ("bill-lines", "bills"):
        for key in pos.keys(kind):
            pos.delete(kind, key)
    pos.set_mode("automatic", Mix(adds=1, changes=0))

    make_round(pos)

    assert pos.keys("bills") == ["B-0001"]
    assert len(pos.keys("bill-lines")) == 1


def test_a_line_is_not_made_while_no_bill_is_held():
    with pytest.raises(Refusal, match="no bill"):
        BILL_LINES.make(random.Random(1), 1, (), Making(date(2027, 1, 31), {"bills": (), "bill-lines": ()}))
