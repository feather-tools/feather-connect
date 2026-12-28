"""How a dataset is split (`ByDay`, `ByMonth`, `ByValue`, `ByKeyHash`) and how change is found (`Cursor`, `Full`, `Events`)."""

from datetime import timedelta

import pytest

import fcon_sdk as fc
from fcon_sdk.change_detection import length_setting
from fcon_sdk.core.partitions import Field, Scheme
from fcon_sdk.partitioning import scheme_of, splits_of


def test_a_month_split_is_the_cores_month_field():
    assert fc.ByMonth("created_at").scheme_field() == Field("month", "month", "created_at")


def test_one_split_or_several_give_the_same_splits():
    assert splits_of("d", fc.ByValue("shop")) == splits_of("d", [fc.ByValue("shop")]) == (fc.ByValue("shop"),)


def test_no_split_gives_none():
    assert splits_of("d", None) == ()


def test_something_that_is_not_a_split_is_refused():
    with pytest.raises(fc.FlowCodeError) as caught:
        splits_of("dataset orders", "created_at")

    assert caught.value.code == "not-a-partition"


def test_a_field_split_twice_is_refused():
    with pytest.raises(fc.FlowCodeError) as caught:
        splits_of("dataset orders", (fc.ByDay("created_at"), fc.ByDay("updated_at")))

    assert caught.value.code == "partition-twice"


def test_days_and_months_in_two_time_zones_are_refused():
    with pytest.raises(fc.FlowCodeError) as caught:
        scheme_of("dataset orders", (fc.ByDay("created_at", "UTC"), fc.ByMonth("closed_at", "Europe/Paris")))

    assert caught.value.code == "two-time-zones"


def test_a_scheme_without_days_or_months_is_in_utc():
    assert scheme_of("d", (fc.ByValue("shop"),)) == Scheme((Field("shop", "value", "shop"),), "UTC")


@pytest.mark.parametrize("make", [fc.ByDay, fc.ByMonth])
def test_an_unknown_time_zone_is_refused(make: type[fc.ByDay | fc.ByMonth]):
    with pytest.raises(fc.FlowCodeError) as caught:
        make("created_at", "Mars/Olympus")

    assert caught.value.code == "unknown-time-zone"


@pytest.mark.parametrize("buckets", [0, -1, True, 2.5])
def test_a_count_of_buckets_below_one_is_refused(buckets: object):
    with pytest.raises(fc.FlowCodeError) as caught:
        fc.ByKeyHash(buckets)  # pyright: ignore[reportArgumentType] - what the test gives

    assert caught.value.code == "bad-buckets"


@pytest.mark.parametrize(
    ("length", "spelled"),
    [
        (timedelta(days=2), "2d"),
        (timedelta(hours=3), "3h"),
        (timedelta(minutes=90), "90m"),
        (timedelta(seconds=45), "45s"),
    ],
)
def test_a_length_is_spelled_in_its_largest_whole_unit(length: timedelta, spelled: str):
    assert length_setting(length) == spelled


def test_a_cursor_is_kept_by_its_field():
    assert fc.Cursor("updated_at", overlap=timedelta(minutes=10)).as_json() == {"kind": "cursor", "field": "updated_at"}


@pytest.mark.parametrize("overlap", [timedelta(seconds=-1), timedelta(milliseconds=500)])
def test_an_overlap_that_is_not_whole_seconds_from_0_is_refused(overlap: timedelta):
    with pytest.raises(fc.FlowCodeError) as caught:
        fc.Cursor("updated_at", overlap=overlap)

    assert caught.value.code == "bad-overlap"


def test_a_full_comparison_holds_deletes_above_a_fifth_by_default():
    assert fc.Full().as_json() == {"kind": "full", "delete_cap": 0.2}


@pytest.mark.parametrize("cap", [0, 1.5, True])
def test_a_delete_cap_outside_0_to_1_is_refused(cap: object):
    with pytest.raises(fc.FlowCodeError) as caught:
        fc.Full(cap)  # pyright: ignore[reportArgumentType] - what the test gives

    assert caught.value.code == "bad-delete-cap"


def test_events_name_their_secret_never_its_value():
    events = fc.Events(secret=fc.Secret("shop_webhook").with_value("s3cret"), signature="hmac-sha256")

    assert events.as_json() == {"kind": "events", "secret": "shop_webhook", "signature": "hmac-sha256"}


def test_events_without_a_signature_are_kept_without_one():
    assert fc.Events().as_json() == {"kind": "events", "secret": None, "signature": None}


def test_a_signature_needs_its_secret_and_its_scheme():
    with pytest.raises(fc.FlowCodeError) as caught:
        fc.Events(secret=fc.Secret("shop_webhook"))

    assert caught.value.code == "half-a-signature"


def test_a_signature_scheme_the_hub_does_not_know_is_refused():
    with pytest.raises(fc.FlowCodeError) as caught:
        fc.Events(secret=fc.Secret("shop_webhook"), signature="hmac-sha1")

    assert caught.value.code == "unknown-signature"


def test_a_comparison_is_kept_by_its_schedule_in_its_canonical_spelling():
    assert fc.Compare(schedule="every 060m").as_json() == {"schedule": "every 60m"}


@pytest.mark.parametrize("schedule", ["nightly", "every 30s", "every 400d"])
def test_a_comparison_schedule_that_is_not_a_schedule_is_refused(schedule: str):
    with pytest.raises(fc.FlowCodeError) as caught:
        fc.Compare(schedule)

    assert caught.value.code == "bad-schedule"
    assert caught.value.where == f"Compare({schedule!r})"
