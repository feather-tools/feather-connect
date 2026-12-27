"""A block as a destination gets it, and its pieces' answers (engine-tasks, decision 7): what the deliver task and `fcon data deliver` share."""

from dataclasses import replace
from uuid import uuid4

import pytest

from fcon_sdk.boundary.delivering import SentPiece
from fcon_sdk.changes import Outcome, Outcomes
from fcon_server.delivery.ledger import Content, Delivery, DeliveryKind
from fcon_server.delivery.outgoing import answers, block_kind, undeleted_answers
from fcon_server.delivery.recording import Answer
from fcon_server.delivery.sending import Change


def a_delivery(kind: DeliveryKind, content: Content) -> Delivery:
    return Delivery(uuid4(), uuid4(), uuid4(), uuid4(), None, 1, kind, content, "applying", None, 5, None, 1, None, 1)


@pytest.mark.parametrize(
    ("kind", "content", "told"),
    [("starting", "state", "starting"), ("live", "state", "complete"), ("live", "changes", "changes")],
)
def test_a_destination_is_told_what_each_block_is(kind: DeliveryKind, content: Content, told: str):
    assert block_kind(a_delivery(kind, content)) == told


SOURCE = Change("1001#0", "1001", "upsert", {"order_id": 1001, "lines": 2}, 3, 7, 5)
SPLIT = [
    SentPiece("1001#0", "upsert", "1001-1", {"line": 1}),
    SentPiece("1001#1", "upsert", "1001-2", {"line": 2}),
    SentPiece("1001#2", "delete", "1001", None),
]


def test_each_piece_sent_is_answered_where_its_source_record_is():
    outcomes = Outcomes(
        {
            "1001#0": Outcome("applied", dest_id="W-1"),
            "1001#1": Outcome("refused", reason="no stock"),
            "1001#2": Outcome("applied"),
        }
    )

    assert answers([SOURCE], SPLIT, outcomes) == [
        Answer("1001#0", "1001", "upsert", {"line": 1}, "applied", "W-1", None, 3, 7, 5, sent_key="1001-1"),
        Answer("1001#1", "1001", "upsert", {"line": 2}, "refused", None, "no stock", 3, 7, 5, sent_key="1001-2"),
        Answer("1001#2", "1001", "delete", None, "applied", None, None, 3, 7, 5, sent_key="1001"),
    ]


def test_a_piece_an_approver_let_go_is_answered_where_it_was_kept_from():
    second = replace(SOURCE, change_id="1001#1", row_index=8)

    [answer] = answers([SOURCE, second], [SPLIT[1]], Outcomes({"1001#1": Outcome("applied")}))

    assert (answer.change_id, answer.row_index) == ("1001#1", 8)


def test_a_delete_the_destination_skips_is_answered_as_skipped():
    assert undeleted_answers([SOURCE], ["1001"]) == [
        Answer("1001#0", "1001", "delete", None, "skipped", None, "the destination skips deletes", 3, 7, 5)
    ]
