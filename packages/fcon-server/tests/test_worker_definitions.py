"""What reading and sealing know of a dataset from its catalog definition (`fcon_server.worker.definitions`).

A dataset that takes events, pushed or polled with webhooks or a comparison beside its cursor, has
reads that may overlap, so each notes the tickets of every answer (several-triggers, decision 6).
"""

import pytest

from fcon_server.store.ids import new_id
from fcon_server.worker.definitions import dataset_of


def orders(**more: object) -> dict[str, object]:
    """The definition of a polled dataset of orders, with `more` of its items."""
    return {
        "key": "order_id",
        "partition": [],
        "time_zone": "UTC",
        "shape": None,
        "allow_empty": False,
        "change": {"kind": "cursor", "field": "updated_at"},
        "event_kind": None,
        **more,
    }


@pytest.mark.parametrize("event_kind", ["full", "trigger"])
def test_a_dataset_that_takes_events_notes_every_answers_tickets(event_kind: str):
    assert dataset_of(new_id(), orders(event_kind=event_kind), new_id()).is_pushed


def test_a_polled_dataset_that_takes_no_events_notes_only_its_candidates_tickets():
    assert not dataset_of(new_id(), orders(), new_id()).is_pushed


def test_the_fields_a_dataset_leaves_out_of_its_fingerprint_come_from_its_definition():
    assert dataset_of(new_id(), orders(fingerprint_exclude=["read_at"]), new_id()).fingerprint_exclude == ("read_at",)


def test_a_definition_that_names_no_exclusions_excludes_nothing():
    assert dataset_of(new_id(), orders(), new_id()).fingerprint_exclude == ()
