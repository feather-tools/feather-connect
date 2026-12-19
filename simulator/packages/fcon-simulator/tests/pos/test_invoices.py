"""Tests of the invoices POS 1 serves (design decision 6).

The invoices changed since a time, oldest change first then by id, a page at a time with
`page_context`; the query's values checked; each invoice's `last_modified_time`, the kit's change
time; no deletions served; the kit's data faults; the invoices automatic mode makes. Spec:
pos-simulator, "Invoices changed since a time, page by page".
"""

import random
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pos_calls import STARTED_AT, Clock, Program

from fcon_simulator.kit import Setting, SystemState
from fcon_simulator.pos import system
from fcon_simulator.pos.invoices import INVOICES

FIRST, SECOND, THIRD = 460000000000001, 460000000000002, 460000000000003


def numbers(answer: dict[str, Any]) -> list[str]:
    return [invoice["invoice_number"] for invoice in answer["invoices"]]


def test_a_read_since_a_time_gets_the_invoices_changed_after_it(signed_in: Program, pos: SystemState, clock: Clock):
    since = clock().isoformat()
    clock.advance(10)
    pos.change("invoices", str(FIRST), {"total": "1500.00"})

    invoices = signed_in.invoices(last_modified_time=since).json()["invoices"]

    assert [(one["invoice_number"], one["total"]) for one in invoices] == [("INV-000001", 1500.0)]


def test_a_changed_invoice_is_served_with_the_time_it_changed(signed_in: Program, pos: SystemState, clock: Clock):
    clock.advance(10)
    pos.change("invoices", str(FIRST), {"total": "1500.00"})

    invoice = signed_in.invoices(last_modified_time=STARTED_AT.isoformat()).json()["invoices"][0]

    assert invoice["last_modified_time"] == (STARTED_AT + timedelta(seconds=10)).isoformat()


def test_invoices_come_oldest_change_first_then_by_id(signed_in: Program, pos: SystemState, clock: Clock):
    clock.advance(10)
    pos.change("invoices", str(THIRD), {"status": "paid"})
    clock.advance(10)
    pos.change("invoices", str(FIRST), {"status": "void"})

    assert numbers(signed_in.invoices().json()) == [
        "INV-000002",
        "INV-000004",
        "INV-000005",
        "INV-000003",
        "INV-000001",
    ]


def test_an_invoice_added_is_served_with_the_time_it_was_added(signed_in: Program, pos: SystemState, clock: Clock):
    clock.advance(10)
    pos.add("invoices", INVOICES.make(random.Random(1), 1))

    invoices = signed_in.invoices().json()["invoices"]

    assert (invoices[-1]["invoice_number"], invoices[-1]["last_modified_time"]) == (
        "INV-000006",
        clock().isoformat(),
    )


def test_the_invoices_come_a_page_at_a_time_each_saying_whether_more_follow(signed_in: Program):
    pages = [signed_in.invoices(page=str(page), per_page="2").json() for page in (1, 2, 3)]

    assert [(numbers(page), page["page_context"]) for page in pages] == [
        (["INV-000001", "INV-000002"], {"page": 1, "per_page": 2, "has_more_page": True}),
        (["INV-000003", "INV-000004"], {"page": 2, "per_page": 2, "has_more_page": True}),
        (["INV-000005"], {"page": 3, "per_page": 2, "has_more_page": False}),
    ]


def test_without_a_page_the_first_200_are_served(signed_in: Program):
    assert signed_in.invoices().json()["page_context"] == {"page": 1, "per_page": 200, "has_more_page": False}


def test_a_page_past_the_last_has_no_invoices(signed_in: Program):
    answer = signed_in.invoices(page="4", per_page="2").json()

    assert (answer["invoices"], answer["page_context"]["has_more_page"]) == ([], False)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("per_page", "0"),
        ("per_page", "201"),
        ("per_page", "two"),
        ("per_page", "-1"),
        ("page", "0"),
        ("page", "1.5"),
        ("page", "9999999999"),
        ("last_modified_time", "yesterday"),
    ],
    ids=[
        "per-page-0",
        "per-page-201",
        "per-page-text",
        "per-page-negative",
        "page-0",
        "page-decimal",
        "page-huge",
        "time-not-iso",
    ],
)
def test_a_query_value_pos_1_cannot_use_is_refused_naming_it(signed_in: Program, name: str, value: str):
    answer = signed_in.invoices(**{name: value})

    assert (answer.status_code, answer.json()) == (400, {"code": 1001, "message": f"{name} is invalid"})


def test_a_deleted_invoice_is_no_longer_served_and_no_deletion_is(signed_in: Program, pos: SystemState, clock: Clock):
    since = clock().isoformat()
    clock.advance(10)
    pos.delete("invoices", str(SECOND))

    answer = signed_in.invoices(last_modified_time=since).json()

    assert (answer["invoices"], sorted(answer)) == ([], ["code", "invoices", "message", "page_context"])


def test_the_kits_data_faults_apply_to_the_invoices(signed_in: Program, pos: SystemState):
    pos.set_scenario("duplicates", Setting(on=True))

    assert len(signed_in.invoices().json()["invoices"]) == 10


def test_after_a_reset_every_invoice_is_served_as_changed_at_the_reset(
    signed_in: Program, pos: SystemState, clock: Clock
):
    clock.advance(10)
    pos.change("invoices", str(FIRST), {"total": "1500.00"})
    clock.advance(10)
    pos.reset()
    reset_at = clock()
    clock.advance(10)

    invoices = signed_in.invoices().json()["invoices"]

    assert {invoice["last_modified_time"] for invoice in invoices} == {reset_at.isoformat()}


def test_the_time_served_is_the_one_a_read_since_a_time_goes_by(clock: Clock):
    pos = SystemState(system(), clock=clock)
    clock.advance(10)  # the app is built after the state
    program = Program(TestClient(pos.system.app(pos)))
    program.sign_in()

    served = {invoice["last_modified_time"] for invoice in program.invoices().json()["invoices"]}
    since_just_before = program.invoices(last_modified_time=(STARTED_AT - timedelta(seconds=1)).isoformat())
    since_then = program.invoices(last_modified_time=STARTED_AT.isoformat())

    assert served == {STARTED_AT.isoformat()}
    assert (len(since_just_before.json()["invoices"]), since_then.json()["invoices"]) == (5, [])


def test_the_maker_makes_a_new_invoice_after_the_starting_five_from_the_seed():
    made = INVOICES.make(random.Random(7), 1)

    assert (made["invoice_id"], made["invoice_number"], made["currency_code"]) == (
        460000000000006,
        "INV-000006",
        "INR",
    )
    assert made == INVOICES.make(random.Random(7), 1)
