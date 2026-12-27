"""The rule that orders two copies of a record by their tickets (newest-version-wins, design decisions 1 and 2; ADR 0053).

Plain values: no database, no clock. A copy is compared with the kept one: newer, older, not
sure, or the same content.
"""

import pytest

from fcon_server.data.tickets import Tickets, compare, later_of

KEPT = Tickets(asked=10, answered=12)


def test_a_copy_asked_after_the_kept_answer_is_newer():
    assert compare(Tickets(asked=15, answered=16), KEPT, same_content=False) == "newer"


def test_a_copy_answered_before_the_kept_one_was_asked_is_older():
    assert compare(Tickets(asked=5, answered=8), KEPT, same_content=False) == "older"


@pytest.mark.parametrize(
    "copy",
    [Tickets(asked=11, answered=30), Tickets(asked=5, answered=11), Tickets(asked=5, answered=30)],
    ids=["asked-between", "answered-between", "around"],
)
def test_a_copy_that_overlapped_the_kept_one_with_other_content_is_not_sure(copy: Tickets):
    assert compare(copy, KEPT, same_content=False) == "not_sure"


def test_a_copy_with_the_kept_content_is_the_same_however_it_overlapped():
    assert compare(Tickets(asked=11, answered=30), KEPT, same_content=True) == "same"


def test_a_copy_answering_the_same_question_as_the_kept_one_is_newer():
    """Copies with the same asked ticket answer one question: the later one wins, as a poll sealed in parts."""
    assert compare(Tickets(asked=10, answered=11), KEPT, same_content=False) == "newer"


def test_any_copy_is_newer_than_one_kept_before_the_upgrade():
    assert compare(Tickets(asked=1, answered=2), None, same_content=False) == "newer"


def test_the_kept_tickets_move_up_to_the_later_of_each():
    assert later_of(KEPT, Tickets(asked=11, answered=9)) == Tickets(asked=11, answered=12)


def test_tickets_moved_up_from_none_are_the_copys():
    assert later_of(None, Tickets(asked=3, answered=4)) == Tickets(asked=3, answered=4)
