"""Tests of the kit's entries (fcon_simulator.entries).

A kind's fields, checked at the edge, and what a refusal says (design decision 2, task 3.1).
"""

import random

import pytest

from fcon_simulator.entries import EntryKind, Field, Refusal

PRODUCTS = EntryKind(
    name="products",
    label="Products",
    key="code",
    fields=(
        Field("code", "Code"),
        Field("price", "Price", kind="decimal"),
        Field("stock", "Stock", kind="integer"),
        Field("valid_from", "Valid from", kind="date"),
    ),
)


def test_a_whole_entry_is_kept_in_its_canonical_form():
    entry = PRODUCTS.parse({"code": "P-1", "price": 25, "stock": "7", "valid_from": "2027-01-31"})

    assert entry == {"code": "P-1", "price": "25.00", "stock": 7, "valid_from": "2027-01-31"}


def test_a_decimal_keeps_the_places_its_field_names():
    rate = Field("rate", "Rate", kind="decimal", places=4)

    assert rate.parse("0.12345") == "0.1235"


@pytest.mark.parametrize(
    ("field", "value", "says"),
    [
        (Field("price", "Price", kind="decimal"), "cheap", "Price must be a number"),
        (Field("price", "Price", kind="decimal"), "NaN", "Price must be a number"),
        (Field("price", "Price", kind="decimal"), True, "Price must be a number"),
        (Field("stock", "Stock", kind="integer"), "7.5", "Stock must be a whole number"),
        (Field("stock", "Stock", kind="integer"), False, "Stock must be a whole number"),
        (Field("stock", "Stock", kind="integer"), 7.0, "Stock must be a whole number"),
        (Field("stock", "Stock", kind="integer"), "--5", "Stock must be a whole number"),
        (Field("stock", "Stock", kind="integer"), "\u00b2", "Stock must be a whole number"),
        (Field("stock", "Stock", kind="integer"), "9" * 4301, "Stock must be a whole number"),
        (Field("stock", "Stock", kind="integer"), 10**18, "Stock must be a whole number"),
        (Field("price", "Price", kind="decimal"), "1e30", "Price must be a smaller number"),
        (Field("valid_from", "Valid from", kind="date"), "31.01.2027", "Valid from must be a date"),
        (Field("valid_from", "Valid from", kind="date"), 20270131, "Valid from must be a date"),
        (Field("code", "Code"), 12, "Code must be text"),
        (Field("code", "Code"), "   ", "Code must not be empty"),
        (Field("code", "Code"), "x" * 201, "Code must be at most 200 characters"),
    ],
    ids=[
        "word",
        "not-a-number",
        "boolean",
        "fraction",
        "boolean-integer",
        "float-integer",
        "two-minus-signs",
        "superscript-digit",
        "too-many-digits",
        "too-large-number",
        "too-large-decimal",
        "other-format",
        "number-date",
        "number-text",
        "blank",
        "too-long",
    ],
)
def test_a_value_its_field_cannot_hold_is_refused(field: Field, value: object, says: str):
    with pytest.raises(Refusal, match=says):
        field.parse(value)


def test_text_is_kept_without_the_spaces_around_it():
    assert Field("code", "Code").parse("  P-1 ") == "P-1"


def test_an_entry_missing_a_field_is_refused():
    with pytest.raises(Refusal, match="missing: price, stock"):
        PRODUCTS.parse({"code": "P-1", "valid_from": "2027-01-31"})


@pytest.mark.parametrize("key", [".", "..", " .. "])
def test_a_key_that_is_a_dot_segment_is_refused(key: str):
    with pytest.raises(Refusal, match="Code cannot be"):
        PRODUCTS.parse({"code": key}, partial=True)


def test_a_field_the_kind_does_not_have_is_refused():
    with pytest.raises(Refusal, match="Products have no field 'colour'"):
        PRODUCTS.parse({"code": "P-1", "colour": "red"}, partial=True)


def test_a_partial_entry_holds_only_the_fields_given():
    assert PRODUCTS.parse({"price": "3"}, partial=True) == {"price": "3.00"}


def test_a_kind_finds_its_fields_by_name():
    assert PRODUCTS.field("stock").label == "Stock"


def test_a_kind_made_without_its_key_among_the_fields_is_a_mistake():
    with pytest.raises(ValueError, match="key 'id' is not among its fields"):
        EntryKind(name="things", label="Things", key="id", fields=(Field("code", "Code"),))


def test_a_new_entry_is_made_from_the_fields_when_the_kind_has_no_maker():
    entry = PRODUCTS.make(random.Random(1), 7)

    assert entry["code"] == "products-00007"
    assert PRODUCTS.parse(entry) == entry


def test_the_same_random_numbers_make_the_same_entry():
    assert PRODUCTS.make(random.Random(3), 1) == PRODUCTS.make(random.Random(3), 1)


def test_a_kind_with_a_maker_makes_its_entries_with_it():
    kind = EntryKind(
        name="things", label="Things", key="code", fields=(Field("code", "Code"),),
        maker=lambda rng, number: {"code": f"T-{number}"},
    )  # fmt: skip

    assert kind.make(random.Random(1), 4) == {"code": "T-4"}


def test_a_text_field_that_is_not_the_key_gets_a_made_value_with_its_label():
    kind = EntryKind(name="things", label="Things", key="code", fields=(Field("code", "Code"), Field("name", "Name")))

    assert kind.make(random.Random(1), 2)["name"] == "Name 2"


NUMBERED = EntryKind(
    name="orders",
    label="Orders",
    key="number",
    fields=(Field("number", "Number", kind="integer"), Field("name", "Name")),
)


def test_a_whole_number_key_is_made_as_the_next_number_after_those_taken():
    entry = NUMBERED.make(random.Random(1), 1, taken=["3", "12", "-4"])

    assert entry["number"] == 13
    assert NUMBERED.parse(entry) == entry


def test_a_whole_number_key_starts_at_one_when_none_is_taken():
    assert NUMBERED.make(random.Random(1), 5)["number"] == 1


def test_a_date_key_is_made_as_its_field_makes_a_date():
    dated = EntryKind(name="days", label="Days", key="day", fields=(Field("day", "Day", kind="date"),))

    entry = dated.make(random.Random(1), 1)

    assert dated.parse(entry) == entry


def test_a_seeing_maker_made_alone_sees_the_keys_taken():
    kind = EntryKind(
        name="things", label="Things", key="code", fields=(Field("code", "Code"),),
        seeing_maker=lambda rng, number, making: {"code": f"{making.today}-{len(making.held['things'])}"},
    )  # fmt: skip

    assert kind.make(random.Random(1), 1, taken=["a", "b"]) == {"code": "2027-01-01-2"}


def test_a_seeing_maker_made_alone_sees_no_key_of_another_kind():
    kind = EntryKind(
        name="prices", label="Prices", key="code", fields=(Field("code", "Code"),),
        seeing_maker=lambda rng, number, making: {"code": f"for {len(making.held['products'])} products"},
    )  # fmt: skip

    assert kind.make(random.Random(1), 1) == {"code": "for 0 products"}


def test_a_seeing_maker_is_given_what_it_sees_whatever_its_signature():
    def maker(*args: object) -> dict[str, object]:
        return {"code": "sees" if len(args) == 3 else "sees nothing"}

    kind = EntryKind(name="things", label="Things", key="code", fields=(Field("code", "Code"),), seeing_maker=maker)

    assert kind.make(random.Random(1), 1) == {"code": "sees"}


def test_a_kind_with_two_makers_is_refused():
    with pytest.raises(ValueError, match="one maker"):
        EntryKind(
            name="things", label="Things", key="code", fields=(Field("code", "Code"),),
            maker=lambda rng, number: {"code": "a"}, seeing_maker=lambda rng, number, making: {"code": "b"},
        )  # fmt: skip
