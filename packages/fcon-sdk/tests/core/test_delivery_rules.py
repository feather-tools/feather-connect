"""The core's delivery rules: keys and idempotency keys, order, split pieces, `maybe_sent` and the order of `find()` calls (`fcon_sdk.core`)."""

import hashlib
from dataclasses import replace
from datetime import UTC, datetime

import pytest

import fcon_sdk as fc
from fcon_sdk.changes import BlockKind
from fcon_sdk.core.fingerprints import canonical_json, record_fingerprint
from fcon_sdk.core.keys import block_key, change_id, idem_key, key_of, record_key
from fcon_sdk.core.order import last_copies, may_start
from fcon_sdk.core.partitions import Field, Scheme, partition_of
from fcon_sdk.core.sending import find_before_write, is_maybe_sent, outcomes_of, outcomes_or_retry


class SearchingApi(fc.Destination):
    """A destination that searches before it creates; `found` is what an earlier attempt sent."""

    write_mode = "upsert"
    repeat_safe = "search_first"

    def __init__(self, found: dict[str, fc.Outcome]) -> None:
        super().__init__("api")
        self.found = found
        self.asked: list[str] = []

    def write_each(self, ctx: fc.Context, change: fc.Change) -> fc.Outcome:
        return fc.Outcome("applied")

    def find(self, ctx: fc.Context, change: fc.Change) -> fc.Outcome | None:
        self.asked.append(change.change_id)
        return self.found.get(change.change_id)


def change(key: str, maybe_sent: bool = False, index: int = 0) -> fc.Change:
    piece = change_id(key, index)
    return fc.Change(piece, "upsert", key, {"order_id": key}, idem_key("d:1", piece), maybe_sent=maybe_sent)


def block_of(*changes: fc.Change) -> fc.ChangeBlock:
    return fc.ChangeBlock("d", 1, fc.Partition({}), "changes", "d:1", changes)


# -- keys -----------------------------------------------------------------------------------------


def test_a_records_key_is_its_key_fields_value_as_text():
    assert record_key({"order_id": 1001}, "order_id") == "1001"


def test_a_record_without_its_key_is_refused():
    with pytest.raises(ValueError, match="order_id"):
        record_key({"order_id": None}, "order_id")


def test_a_change_id_is_the_key_and_its_split_index():
    assert (change_id("1001"), change_id("1001", 2)) == ("1001#0", "1001#2")


def test_a_key_holding_a_hash_sign_is_read_back_whole():
    assert key_of(change_id("A#7", 1)) == "A#7"


def test_a_block_key_is_its_delivery_and_number():
    assert block_key("0193-delivery", 4) == "0193-delivery:4"


def test_an_idempotency_key_is_the_sha256_of_the_block_key_and_the_change_id():
    assert idem_key("d:1", "1001#0") == hashlib.sha256(canonical_json(["d:1", "1001#0"]).encode()).hexdigest()


def test_the_pieces_of_one_record_have_their_own_idempotency_keys():
    assert idem_key("d:1", "1001#0") != idem_key("d:1", "1001#1")


def test_a_retry_of_a_delivery_gives_the_same_keys_and_a_replay_new_ones():
    assert idem_key(block_key("d", 1), "1001#0") == idem_key(block_key("d", 1), "1001#0")
    assert idem_key(block_key("replay", 1), "1001#0") != idem_key(block_key("d", 1), "1001#0")


# -- fingerprints and partitions ------------------------------------------------------------------


def test_a_field_left_out_of_the_fingerprint_changes_nothing():
    first = {"order_id": 1001, "read_at": "09:30"}
    again = {"order_id": 1001, "read_at": "09:45"}

    assert record_fingerprint(first, None, exclude=("read_at",)) == record_fingerprint(
        again, None, exclude=("read_at",)
    )
    assert record_fingerprint(first, ["order_id", "read_at"], ("read_at",)) == record_fingerprint(again, ["order_id"])


def test_a_record_goes_to_its_slice_with_the_slices_utc_range():
    scheme = Scheme((Field("day", "day", "created_at"),), "UTC")

    partition = partition_of(scheme, {"created_at": "2026-10-18T09:30:00+00:00"}, "1001")

    assert partition == fc.Partition(
        {"day": "2026-10-18"}, datetime(2026, 10, 18, tzinfo=UTC), datetime(2026, 10, 19, tzinfo=UTC)
    )


# -- order ----------------------------------------------------------------------------------------


def test_the_last_copy_of_a_key_counts_in_the_order_last_copies_were_read():
    records = [{"order_id": 1, "v": "a"}, {"order_id": 2, "v": "b"}, {"order_id": 1, "v": "c"}]

    assert last_copies(records, "order_id") == [{"order_id": 2, "v": "b"}, {"order_id": 1, "v": "c"}]


def test_a_version_starts_only_when_every_earlier_one_is_done_on_its_route():
    assert may_start(["applied", "skipped", "superseded", "reversed", "lost"])
    assert may_start([])
    assert not may_start(["applied", "failed"])
    assert not may_start(["held"])


# -- maybe sent and find() -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("started_before", "complete", "maybe_sent"),
    [(False, False, False), (True, True, False), (True, False, True)],
)
def test_a_block_is_maybe_sent_after_an_attempt_that_started_without_full_outcomes(
    started_before: bool, complete: bool, maybe_sent: bool
):
    assert is_maybe_sent(started_before, complete) is maybe_sent


def test_find_is_asked_only_about_maybe_sent_changes_in_the_blocks_order(ctx: fc.Context):
    found = {"1003#0": fc.Outcome("already_current", dest_id="api-3")}
    api = SearchingApi(found)
    block = block_of(change("1001"), change("1002", maybe_sent=True), change("1003", maybe_sent=True))

    outcomes, remaining = find_before_write(api, ctx, block)

    assert api.asked == ["1002#0", "1003#0"]
    assert outcomes == {"1003#0": fc.Outcome("already_current", dest_id="api-3")}
    assert [each.change_id for each in remaining.changes] == ["1001#0", "1002#0"]
    assert remaining.block_key == block.block_key


class Listening(fc.Destination):
    """A destination that keeps the size and kind of each block it is told to write."""

    write_mode = "upsert"
    repeat_safe = "update_by_key"

    def __init__(self) -> None:
        super().__init__("dw")
        self.written: list[tuple[int, str]] = []

    def write(self, ctx: fc.Context, block: fc.ChangeBlock) -> fc.Outcomes:
        self.written.append((len(block.changes), block.kind))
        return fc.Outcomes.all_applied(block)


@pytest.mark.parametrize(
    ("kind", "written"), [("complete", [(0, "complete")]), ("starting", [(0, "starting")]), ("changes", [])]
)
def test_only_a_slices_complete_records_are_written_when_there_are_none(
    ctx: fc.Context, kind: BlockKind, written: list[tuple[int, str]]
):
    destination = Listening()

    outcomes_of(destination, ctx, replace(block_of(), kind=kind), reversing=False)

    assert destination.written == written


def test_a_complete_block_found_whole_is_not_written_as_an_empty_one(ctx: fc.Context):
    sent_before = SearchingApi({"1001#0": fc.Outcome("applied", dest_id="W-1")})
    block = replace(block_of(change("1001", maybe_sent=True)), kind="complete")

    assert outcomes_of(sent_before, ctx, block, reversing=False) == {"1001#0": fc.Outcome("applied", dest_id="W-1")}


def test_a_destination_that_does_not_search_first_is_never_asked(crm: fc.Destination, ctx: fc.Context):
    block = block_of(change("1001", maybe_sent=True))

    outcomes, remaining = find_before_write(crm, ctx, block)

    assert (outcomes, remaining) == ({}, block)


def test_full_outcomes_are_taken():
    block = block_of(change("1001"))
    outcomes = fc.Outcomes.all_applied(block)

    assert outcomes_or_retry(block, outcomes) is outcomes


def test_a_change_the_destination_gives_no_outcome_for_makes_the_block_a_retry():
    block = block_of(change("1001"), change("1002"), change("1003"))

    with pytest.raises(fc.Retry) as caught:
        outcomes_or_retry(block, fc.Outcomes({"1001#0": fc.Outcome("applied")}))

    assert caught.value.reason == "the destination gave no outcome for 2 change(s), the first 1002#0"
