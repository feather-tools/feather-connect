"""How a part of a hold is written in a form, a command and an address (dashboard-pages, design decisions 11 and 12)."""

import pytest

from fcon_server.delivery.parts import Group, Part, group_of


def test_a_group_is_written_by_its_field_and_digest_and_read_back():
    group = Group("price=band", "ab" * 32)

    assert group.text == "price=band=" + "ab" * 32
    assert group_of(group.text) == group


@pytest.mark.parametrize("text", ["", "department", "department=dairy", "=" + "ab" * 32, "department=" + "zz" * 32])
def test_a_text_that_names_no_group_is_none(text: str):
    assert group_of(text) is None


def test_a_part_is_all_of_a_hold_when_nothing_but_kinds_is_named():
    assert Part(kinds=frozenset({"changes"})).is_all
    assert not Part(group=Group("department", "ab" * 32)).is_all
    assert not Part(rule="-").is_all
