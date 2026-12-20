"""The contract's types: positions and partitions as capped JSON, blocks, changes, outcomes, `Retry` and `Fail`, `Skip`, the contract's version."""

from datetime import UTC, datetime, timedelta

import pytest

import fcon_sdk as fc
from fcon_sdk.values import LARGEST_JSON, checked_json


def test_plain_json_is_kept_as_it_is():
    position = {"updated_at": "2026-10-18T09:30:00Z", "after": [1002, None, True, 1.5]}

    assert checked_json(position, "a position") is position


@pytest.mark.parametrize("value", [{"at": timedelta(1)}, {1: "a"}, ["a", {"b"}]])
def test_a_value_json_cannot_hold_as_it_is_is_refused(value: object):
    with pytest.raises(fc.FlowCodeError) as caught:
        checked_json(value, "a position")

    assert caught.value.code == "not-json"


def test_a_value_larger_than_the_cap_is_refused():
    with pytest.raises(fc.FlowCodeError) as caught:
        checked_json("x" * LARGEST_JSON, "a block's read cursor")

    assert caught.value.code == "json-too-large"
    assert caught.value.where == "a block's read cursor"


def test_a_block_keeps_its_records_cursor_deletes_and_last():
    block = fc.Block(iter([{"order_id": 1001}]), cursor={"after": 1001}, deletes=[fc.Deleted("1000")], last=True)

    assert block.records == ({"order_id": 1001},)
    assert block.deletes == (fc.Deleted("1000"),)
    assert (block.cursor, block.last) == ({"after": 1001}, True)


def test_an_empty_read_is_one_last_block():
    assert fc.Block(last=True) == fc.Block((), None, (), True)


def test_a_block_with_a_cursor_json_cannot_hold_is_refused():
    with pytest.raises(fc.FlowCodeError):
        fc.Block(cursor={"at": timedelta(1)})  # pyright: ignore[reportArgumentType] - what the test gives


def test_a_block_keeps_the_time_its_source_closed_through():
    closed = datetime(2026, 10, 19, tzinfo=UTC)

    assert fc.Block(last=True, closed_through=closed).closed_through == closed


def test_a_block_closes_nothing_unless_its_source_says_so():
    assert fc.Block(last=True).closed_through is None


def test_a_block_closed_through_a_time_without_its_zone_is_refused():
    with pytest.raises(fc.FlowCodeError) as caught:
        fc.Block(last=True, closed_through=datetime(2026, 10, 19))

    assert caught.value.code == "naive-closed-through"


def test_a_partition_keeps_its_values_and_checks_them():
    assert fc.Partition({"day": "2026-10-18"}).values == {"day": "2026-10-18"}
    with pytest.raises(fc.FlowCodeError):
        fc.Partition({"day": {"2026-10-18"}})  # pyright: ignore[reportArgumentType] - what the test gives


def test_a_source_change_is_an_upsert():
    assert fc.SourceChange("1001", {"order_id": 1001}).op == "upsert"


def test_all_applied_answers_every_change_of_a_block():
    changes = tuple(fc.Change(f"{key}#0", "upsert", key, {}, f"idem-{key}") for key in ("1001", "1002"))
    block = fc.ChangeBlock("delivery-1", 1, fc.Partition({}), "changes", "delivery-1:1", changes)

    assert fc.Outcomes.all_applied(block) == {"1001#0": fc.Outcome("applied"), "1002#0": fc.Outcome("applied")}


def test_a_retry_keeps_its_wait_and_reason():
    retry = fc.Retry(after=timedelta(seconds=30), reason="rate limited")

    assert (retry.after, retry.reason, str(retry)) == (timedelta(seconds=30), "rate limited", "rate limited")


def test_a_retry_with_a_negative_wait_is_refused():
    with pytest.raises(fc.FlowCodeError) as caught:
        fc.Retry(after=timedelta(seconds=-1))

    assert caught.value.code == "negative-wait"


def test_a_fail_keeps_its_reason():
    assert fc.Fail("the account is closed").reason == "the account is closed"


def test_skip_is_one_value_that_prints_as_its_name():
    assert fc.Skip is fc.SkipType.SKIP
    assert repr(fc.Skip) == "Skip"


def test_a_package_for_a_supported_contract_is_accepted():
    assert fc.check_contract("shop-flows", fc.CONTRACT) is None


def test_a_package_for_a_contract_this_library_does_not_support_is_refused():
    with pytest.raises(fc.FlowCodeError) as caught:
        fc.check_contract("shop-flows", 2)

    assert caught.value.code == "contract-not-supported"
    assert caught.value.message == "the package targets contract 2, and this flow library supports contract 1"
    assert caught.value.fix.startswith("Install a flow library that supports contract 2")
