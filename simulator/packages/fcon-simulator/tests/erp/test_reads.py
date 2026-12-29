"""Tests of ERP 1's reads: materials and prices, a page at a time, changed since a time, one alone (task 3.2).

Spec: erp-simulator, "Only the materials or prices changed since a time", "A program signs in with
its client details", "Materials and their prices, a page at a time", "One material or price read alone".
"""

import pytest
from erp_calls import Program
from shop_system import Clock

from fcon_simulator.erp import system
from fcon_simulator.kit import Setting, SystemState

START_TEXT = "2027-01-31T08:00:00.000000Z"  # the test clock's start, as ERP 1 writes a time


def test_the_system_is_erp_1_at_its_own_address():
    erp = system()

    assert (erp.name, erp.title) == ("erp-1", "ERP 1")


def test_a_program_signed_in_reads_the_five_materials(signed_in: Program):
    answer = signed_in.get("materials")

    assert answer.status_code == 200
    assert [material["material"] for material in answer.json()["materials"]] == [
        "FG-1001",
        "FG-1002",
        "FG-1003",
        "TEA-001",
        "TEA-002",
    ]
    assert answer.json()["has_more"] is False


def test_a_material_is_served_with_its_name_unit_and_change_time(signed_in: Program):
    tea = signed_in.get("materials/TEA-001").json()

    assert tea == {"material": "TEA-001", "name": "Masala tea", "unit": "PC", "changed_at": START_TEXT}


def test_a_price_is_served_in_rupees_with_two_places(signed_in: Program):
    price = signed_in.get("prices/TEA-001").json()

    assert price == {"material": "TEA-001", "amount": "120.00", "currency": "INR", "changed_at": START_TEXT}


def test_the_starting_prices(signed_in: Program):
    prices = {price["material"]: price["amount"] for price in signed_in.get("prices").json()["prices"]}

    assert prices == {
        "FG-1001": "349.00",
        "FG-1002": "129.00",
        "FG-1003": "59.00",
        "TEA-001": "120.00",
        "TEA-002": "110.00",
    }


def test_a_program_without_a_token_is_told_to_sign_in(program: Program):
    answer = program.get("materials")

    assert answer.status_code == 401
    assert "materials" not in answer.json()


def test_the_prices_come_in_pages_of_the_size_asked(signed_in: Program):
    pages = [signed_in.get("prices", per_page="2", page=str(page)).json() for page in (1, 2, 3)]

    assert [len(page["prices"]) for page in pages] == [2, 2, 1]
    assert [page["has_more"] for page in pages] == [True, True, False]


def test_only_the_price_changed_since_a_time_is_read(signed_in: Program, state: SystemState, clock: Clock):
    clock.advance(60)
    noted = "2027-01-31T08:00:30Z"
    state.change("prices", "TEA-001", {"amount": "135.00"})

    prices = signed_in.get("prices", changed_since=noted).json()["prices"]

    assert [(price["material"], price["amount"]) for price in prices] == [("TEA-001", "135.00")]


def test_the_oldest_change_comes_first(signed_in: Program, state: SystemState, clock: Clock):
    clock.advance(60)
    state.change("materials", "FG-1001", {"name": "Espresso machine, new"})

    materials = signed_in.get("materials").json()["materials"]

    assert [material["material"] for material in materials][-1] == "FG-1001"


def test_a_time_sent_back_from_a_change_time_reads_nothing_older(signed_in: Program):
    noted = signed_in.get("materials/TEA-001").json()["changed_at"]

    assert signed_in.get("materials", changed_since=noted).json()["materials"] == []


def test_a_deleted_material_is_not_there(signed_in: Program, state: SystemState):
    state.delete("materials", "TEA-001")

    answer = signed_in.get("materials/TEA-001")

    assert answer.status_code == 404
    assert "TEA-001" in answer.json()["error"]


def test_the_data_faults_apply_to_a_read(signed_in: Program, state: SystemState):
    state.set_scenario("duplicates", Setting(on=True))

    assert len(signed_in.get("materials").json()["materials"]) == 10


@pytest.mark.parametrize(
    ("params", "says"),
    [
        ({"changed_since": "yesterday"}, "changed_since"),
        ({"page": "0"}, "page"),
        ({"page": "one"}, "page"),
        ({"per_page": "201"}, "per_page"),
        ({"per_page": "1234567890"}, "per_page"),
    ],
)
def test_a_query_value_it_cannot_use_is_a_bad_request(signed_in: Program, params: dict[str, str], says: str):
    answer = signed_in.get("prices", **params)

    assert answer.status_code == 400
    assert says in answer.json()["error"]


def test_a_common_scenario_is_answered_in_its_error_format(signed_in: Program, state: SystemState):
    state.set_scenario("call-limit-reached", Setting(on=True))

    answer = signed_in.get("materials")

    assert (answer.status_code, answer.headers["Retry-After"]) == (429, "60")
    assert "Too many calls" in answer.json()["error"]


def test_its_tokens_expire_when_a_test_says_so(signed_in: Program, state: SystemState):
    state.set_scenario("access-tokens-expired", Setting(on=True))

    assert signed_in.get("materials").status_code == 401
