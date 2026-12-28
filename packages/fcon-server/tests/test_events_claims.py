"""The plain rules of an event seal's claim (events-and-readiness, design decision 4): its order, and what fits one frame.

Events stored by one call share their time, so their ids, time-ordered, keep the order stored. A
claim hands the host no more events than one `read` frame carries: its header and body have caps.
"""

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fcon_sdk.boundary.event_reads import EventRecord, spelled_event
from fcon_sdk.boundary.frames import BLOCK_CAP, HEADER_CAP
from fcon_server.events.claims import Chosen, ClaimedEvent, chosen, cut_to_fit, fitting, in_claim_order
from fcon_server.events.ordering import EventMark

TEN = datetime(2026, 10, 18, 10, 0, tzinfo=UTC)


def an_event(
    number: int,
    key: str = "1001",
    payload_text: str | None = None,
    sequence: int | None = None,
    event_time: datetime | None = None,
) -> ClaimedEvent:
    return ClaimedEvent(UUID(int=number), TEN, "full", key, sequence, event_time, payload_text, False, 0)


def test_events_stored_together_keep_the_order_stored():
    first, second = an_event(1), an_event(2)

    assert in_claim_order([second, first]) == [first, second]


def test_a_keys_events_are_claimed_in_the_order_stored_whatever_their_numbers():
    """Review F3: a frame's cut then never leaves an earlier-stored event for a later claim."""
    paid = an_event(1)
    shipped = an_event(2, sequence=1)

    assert in_claim_order([shipped, paid]) == [paid, shipped]


def test_of_a_keys_events_that_cannot_be_compared_the_one_stored_last_counts():
    paid = an_event(1, payload_text='{"status": "paid"}')
    shipped = an_event(2, payload_text='{"status": "shipped"}', sequence=1)

    assert chosen(in_claim_order([paid, shipped]), {}).sent == (shipped,)


def test_an_event_older_than_the_kept_one_never_hides_a_newer_one_of_its_key():
    """Review F4: the retry numbered 9 is older than the kept 10; the update of 10:05 still counts."""
    update = an_event(1, payload_text='{"status": "paid"}', event_time=TEN + timedelta(minutes=5))
    retry = an_event(2, payload_text='{"status": "new"}', sequence=9)

    assert chosen([update, retry], {"1001": EventMark(10, TEN)}).sent == (update,)


def test_an_event_stored_with_its_record_is_fetched_once_the_definition_in_force_fetches():
    """Newest-version-wins, design decision 6: whether an event is fetched is decided at its seal, not by how it was stored."""
    sent_whole = an_event(1, payload_text='{"status": "as-sent"}')

    assert chosen([sent_whole], {}, fetches=True) == Chosen(fetch=("1001",))


def test_a_claim_hands_over_no_more_keys_than_a_frames_header_holds():
    claimed = [an_event(number, key=f"{number:0200d}") for number in range(500)]

    count = fitting(claimed)

    spelled = [{"key": each.key, "deleted": each.is_deleted} for each in claimed[:count]]
    assert (count < 500, len(json.dumps(spelled)) < HEADER_CAP // 2) == (True, True)


def test_a_claim_counts_the_fields_its_events_name_as_null_in_the_frames_header():
    record = json.dumps({f"field_{number:040d}": None for number in range(100)})
    claimed = [an_event(number, key=str(number), payload_text=record) for number in range(500)]

    count = fitting(claimed)

    spelled = [spelled_event(EventRecord(each.key, each.payload)) for each in claimed[:count]]
    assert (count < 500, len(json.dumps(spelled)) < HEADER_CAP // 2) == (True, True)


def test_a_claim_hands_over_no_more_records_than_a_frames_body_holds():
    record = json.dumps({"order_id": 1001, "note": "x" * (256 * 1024)})
    claimed = [an_event(number, key=str(number), payload_text=record) for number in range(500)]

    count = fitting(claimed)

    assert (count < 500, count * len(record) <= BLOCK_CAP // 2) == (True, True)


def test_a_claim_hands_over_its_first_event_however_large():
    assert fitting([an_event(1, payload_text="x" * BLOCK_CAP)]) == 1


def test_a_claim_that_fits_is_handed_over_whole():
    assert fitting([an_event(number, key=str(number)) for number in range(500)]) == 500


def test_a_claim_cut_to_one_frame_keeps_the_earliest_stored_events_whatever_their_keys():
    """Adversarial round 7, L1-3: cut by key, a key sorting late but stored first could be let go for ever."""
    record = json.dumps({"order_id": 1001, "note": "x" * (256 * 1024)})
    oldest = ClaimedEvent(UUID(int=1), TEN, "full", "zzz", None, None, record, False, 0)
    later = [
        ClaimedEvent(
            UUID(int=number), TEN + timedelta(seconds=number), "full", f"a{number:03}", None, None, record, False, 0
        )
        for number in range(2, 200)
    ]

    kept, let_go = cut_to_fit([*later, oldest])

    assert oldest in kept and oldest not in let_go
    assert kept == in_claim_order(kept)


def test_a_claim_cut_to_one_frame_keeps_a_syncs_events_before_earlier_ones():
    """Sync-by-id, decision 2: manual events go first in their slice, though stored after the webhook's."""
    record = json.dumps({"order_id": 1001, "note": "x" * (256 * 1024)})
    webhook = [
        ClaimedEvent(
            UUID(int=number), TEN + timedelta(seconds=number), "trigger", f"{number}", None, None, record, False, 0
        )
        for number in range(1, 200)
    ]
    synced = ClaimedEvent(UUID(int=999), TEN + timedelta(hours=1), "trigger", "1001", None, None, None, False, 0, True)

    kept, _ = cut_to_fit([*webhook, synced])

    assert synced in kept
