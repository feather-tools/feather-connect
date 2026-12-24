"""How a part of a hold is written in a form, a command and an address (dashboard-pages, design decisions 11 and 12)."""

from uuid import UUID

import pytest

from fcon_server.delivery.hold_changes import Place
from fcon_server.delivery.parts import Group, Part, group_of

PLACE = Place(3, UUID(int=7), 12)


def test_a_group_is_written_by_its_field_and_where_one_of_its_changes_is_kept_and_read_back():
    group = Group("price=band", PLACE)

    assert group.text == f"price=band=3.{UUID(int=7)}.12"
    assert group_of(group.text) == group


@pytest.mark.parametrize(
    "text",
    ["", "department", "department=dairy", f"={PLACE.text}", "department=" + "ab" * 32, "department=3.x.12"]
    + [f"department=03.{UUID(int=7)}.12"],
)
def test_a_text_that_names_no_group_is_none(text: str):
    assert group_of(text) is None


def test_a_part_is_all_of_a_hold_when_nothing_but_kinds_is_named():
    assert Part(kinds=frozenset({"changes"})).is_all
    assert not Part(group=Group("department", PLACE)).is_all
    assert not Part(rule="-").is_all
