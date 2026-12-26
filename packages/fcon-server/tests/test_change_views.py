"""One change as a page prints it: its line, its fields on three sides, and how each is known (approvals)."""

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from fcon_sdk.core.gate_approved import CHANGED_SINCE
from fcon_sdk.review import Review
from fcon_server.change_views import ChangeLine, FieldLine, change_line
from fcon_server.delivery.kept import KeptChange
from fcon_server.delivery.seen import Missing, Side, hidden, seen

MILK = {"name": "Milk 1 l", "price": "200.00"}
WAS = {"name": "Milk 1 l", "price": Decimal("100.00")}


def kept_change(**values: Any) -> KeptChange:
    given: dict[str, Any] = {"op": "upsert", "record": MILK, "current": WAS, "known_from": "destination", **values}
    return KeptChange("1001#0", "1001", sent_key="1001", commit_number=1, block_number=0, row_index=0, **given)


def line(source: Side = Missing.NOT_KNOWN, review: Review | None = None, behind: int = 0, **values: Any) -> ChangeLine:
    return change_line(seen(kept_change(**values), source, review, behind))


@pytest.mark.parametrize(
    ("now", "sent", "says"),
    [
        ("100.00", "200.00", "price 100.00 → 200.00, +100%"),
        ("200", "175", "price 200 → 175, -12.5%"),
        ("3", "4", "price 3 → 4, +33.3%"),
        ("100000", "100001", "price 100000 → 100001, under +0.1%"),
        ("100001", "100000", "price 100001 → 100000, under -0.1%"),
        ("0", "5", "price 0 → 5"),
        ("n/a", "5", "price n/a → 5"),
        ("1", "50000", "price 1 → 50000, +4,999,900%"),
        ("5", None, "price 5 → nothing"),
    ],
)
def test_the_line_says_the_value_now_the_new_one_and_how_far_it_moved(now: str, sent: str | None, says: str):
    assert line(current={"price": now}, record={"price": sent}).says == says


def test_the_line_names_three_fields_and_counts_the_others():
    five = {f"f{each}": "new" for each in range(5)}

    said = line(current=dict.fromkeys(five, "old"), record=five).says

    assert said == "f0 old → new; f1 old → new; f2 old → new; and 2 more fields"


def test_the_line_puts_the_fields_that_matter_first():
    shown = line(review=Review(fields=("price",)), record={"name": "Milk", "price": "200.00"})

    assert shown.says == "price 100.00 → 200.00, +100%; name Milk 1 l → Milk"


@pytest.mark.parametrize(
    ("values", "kind", "says"),
    [
        ({"current": None}, "new", "name Milk 1 l; price 200.00"),
        ({"op": "delete", "record": None}, "delete", "name Milk 1 l; price 100.00"),
        ({"op": "delete", "record": None, "current": None, "known_from": "not known"}, "delete", ""),
        ({"record": WAS}, "update", "nothing it sends differs from what is there now"),
        ({"current": None, "known_from": "not known"}, "update", "name Milk 1 l; price 200.00"),
    ],
    ids=["new", "delete", "delete-unknown", "same", "not-known"],
)
def test_a_record_new_or_deleted_or_unknown_is_told_by_its_fields(values: dict[str, Any], kind: str, says: str):
    shown = line(**values)

    assert (shown.badge.text, shown.says) == (kind, says)


def test_a_deleted_record_is_told_by_the_fields_that_matter():
    assert line(review=Review(fields=("price",)), op="delete", record=None).says == "price 100.00"


def test_a_change_is_titled_by_its_name_with_its_key_beside_it():
    titled, untitled = line(review=Review(title="name")), line()

    assert (titled.title, titled.key) == ("Milk 1 l", "1001")
    assert (untitled.title, untitled.key) == ("1001", None)


def test_the_fields_show_the_three_sides():
    shown = line(source={"price": "180.00", "tags": ["new", 1], "note": ""}, record={**MILK, "best_before": None})

    assert shown.fields == (
        FieldLine("price", "180.00", "200.00", "100.00", is_changed=True, matters=False),
        FieldLine("best_before", "–", "nothing", "–", is_changed=True, matters=False),
        FieldLine("name", "–", "Milk 1 l", "Milk 1 l", is_changed=False, matters=False),
        FieldLine("tags", '["new", 1]', "–", "–", is_changed=False, matters=False),
        FieldLine("note", "an empty text", "–", "–", is_changed=False, matters=False),
    )


@pytest.mark.parametrize(
    ("known_from", "known"),
    [
        ("destination", "The destination was asked, and has no such record."),
        ("last sent", "This route has sent no such record there; the destination was not asked."),
    ],
)
def test_of_a_new_record_it_says_how_it_is_known_not_to_be_there(known_from: str, known: str):
    assert line(current=None, known_from=known_from).known == known


@pytest.mark.parametrize(
    ("known_from", "known"),
    [
        ("destination", "What is there now was read from the destination."),
        ("last sent", "What is there now is what this route sent last; it was not read."),
        ("not known", "What is there now is not known."),
    ],
)
def test_it_says_how_what_is_there_now_is_known(known_from: str, known: str):
    assert line(source=MILK, known_from=known_from).known == known


@pytest.mark.parametrize(
    ("source", "note"),
    [
        (Missing.NOT_THERE, "The source no longer has the record."),
        (Missing.NOT_KNOWN, "The source's record is no longer kept."),
        (MILK, None),
    ],
)
def test_it_says_why_the_sources_record_is_not_shown(source: Side, note: str | None):
    assert line(source=source).source_note == note


def test_a_change_that_moved_since_its_approval_says_so_and_so_do_those_behind():
    again = line(line=CHANGED_SINCE, why=CHANGED_SINCE)

    assert again.waits_again == "The value at the destination changed after this was approved, so it waits again."
    assert again.why is None
    assert (line(behind=1).behind, line(behind=3).behind, line().behind) == (
        "1 later change of it waits behind.",
        "3 later changes of it wait behind.",
        None,
    )


def test_a_hidden_change_says_its_key_what_it_does_and_the_rule():
    values = {"rule": "price-moves", "line": "price moves over 30%", "why": "price moves from 100.00 to 200.00"}

    shown = change_line(hidden(kept_change(**values), 0))

    assert (shown.title, shown.says, shown.why, shown.fields) == ("1001", "", "price moves over 30%", ())
    assert "00.00" not in repr(shown)


def test_a_long_value_is_cut_and_says_how_long_it_is():
    shown = line(current={"note": "a"}, record={"note": "x" * 5000})

    assert shown.fields[0].sent == "x" * 2000 + "… (5,000 characters)"
    assert shown.says == "note a → " + "x" * 60 + "…"


def test_a_number_inside_a_list_or_an_object_is_shown_in_its_own_digits():
    assert line(record={"tax": {"rate": Decimal("5.00"), "since": date(2026, 1, 1)}}).fields[0].sent == (
        '{"rate": "5.00", "since": "2026-01-01"}'
    )


def test_a_change_already_sent_is_told_as_what_was():
    was = change_line(seen(kept_change(known_from="last sent"), Missing.NOT_THERE, None, 0), is_sent=True)

    assert (was.sent_heading, was.now_heading) == ("Was sent", "There before")
    assert (
        was.known
        == "What was there before is what this route had sent last; the destination may have held something else."
    )
    assert was.source_note == "The source no longer had the record."
    same = change_line(seen(kept_change(current=MILK, known_from="last sent"), {}, None, 0), is_sent=True)
    assert same.says == "nothing it sent differs from what was there before"
