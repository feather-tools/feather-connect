"""What a partition scheme gives a record: its slice's values, spelling, UTC bounds and name (`fcon_sdk.core.partitions`)."""

import hashlib
from datetime import UTC, datetime, timedelta

import pytest

from fcon_sdk.core.partitions import (
    Field,
    Scheme,
    SliceNeedsRecordError,
    business_name,
    slice_bounds,
    slice_of,
    slice_of_key,
    slice_values,
    values_key,
)

BY_SHOP_AND_DAY = Scheme((Field("shop", "value", "shop"), Field("day", "day", "ordered_at")))
ORDER = {"order_id": 1002, "shop": 12, "ordered_at": "2026-10-18T09:30:00+00:00", "amount": "12.00"}


# -- a record's slice ------------------------------------------------------------------------------


def test_a_plain_field_gives_its_value():
    assert slice_values(Scheme((Field("shop", "value", "shop"),)), ORDER, key="1002") == {"shop": 12}


def test_a_day_is_the_time_fields_date_in_the_schemes_zone():
    late_in_utc = {"ordered_at": "2026-10-18T23:30:00+00:00"}
    in_berlin = Scheme((Field("day", "day", "ordered_at"),), time_zone="Europe/Berlin")

    assert slice_values(in_berlin, late_in_utc, key="1") == {"day": "2026-10-19"}


def test_a_day_is_taken_from_a_datetime_too():
    record = {"ordered_at": datetime(2026, 10, 18, 9, 30, tzinfo=UTC)}

    assert slice_values(Scheme((Field("day", "day", "ordered_at"),)), record, key="1") == {"day": "2026-10-18"}


def test_a_time_without_an_offset_is_in_the_schemes_zone():
    record = {"ordered_at": "2026-10-18T23:30:00"}
    in_new_york = Scheme((Field("day", "day", "ordered_at"),), time_zone="America/New_York")

    assert slice_values(in_new_york, record, key="1") == {"day": "2026-10-18"}


def test_a_month_is_the_time_fields_year_and_month():
    assert slice_values(Scheme((Field("month", "month", "ordered_at"),)), ORDER, key="1") == {"month": "2026-10"}


def test_a_bucket_comes_from_the_sha256_of_the_key():
    expected = int.from_bytes(hashlib.sha256(b"1002").digest()[:8], "big") % 32

    assert slice_values(Scheme((Field("bucket", "bucket", buckets=32),)), ORDER, key="1002") == {"bucket": expected}


def test_a_dataset_with_no_scheme_has_one_slice():
    assert slice_values(Scheme(), ORDER, key="1002") == {}


def test_a_record_without_the_schemes_field_is_refused():
    with pytest.raises(ValueError, match="shop"):
        slice_values(Scheme((Field("shop", "value", "shop"),)), {"order_id": 1}, key="1")


# -- the slice of a key, with or without its record ------------------------------------------------

BY_BUCKET = Scheme((Field("bucket", "bucket", buckets=32),))


def test_the_slice_of_a_key_with_its_record_comes_from_a_fields_value():
    assert slice_of(Scheme((Field("shop", "value", "shop"),)), "1002", ORDER) == {"shop": 12}


def test_the_slice_of_a_key_with_its_record_comes_from_its_day():
    assert slice_of(BY_SHOP_AND_DAY, "1002", ORDER) == {"shop": 12, "day": "2026-10-18"}


def test_the_slice_of_a_key_alone_is_its_bucket():
    assert slice_of(BY_BUCKET, "1002") == slice_values(BY_BUCKET, ORDER, "1002")


def test_the_slice_of_a_key_alone_in_a_dataset_with_no_scheme_is_the_one_slice():
    assert slice_of(Scheme(), "1002") == {}


def test_the_slice_of_a_key_alone_in_a_split_by_a_field_needs_the_record():
    with pytest.raises(SliceNeedsRecordError, match="the record is needed to know the slice of a split by shop"):
        slice_of(BY_SHOP_AND_DAY, "1002")


def test_needing_the_record_is_a_value_error():
    assert issubclass(SliceNeedsRecordError, ValueError)


# -- the canonical spelling -----------------------------------------------------------------------


def test_values_are_spelled_with_keys_sorted_and_no_spaces():
    assert values_key({"shop": 12, "day": "2026-10-18"}) == '{"day":"2026-10-18","shop":12}'


def test_values_spelled_alike_whatever_their_order():
    assert values_key({"b": 1, "a": "é"}) == values_key({"a": "é", "b": 1})


# -- the slice's start and end in UTC -------------------------------------------------------------


def test_a_day_runs_from_local_midnight_to_the_next_in_utc():
    in_berlin = Scheme((Field("day", "day", "ordered_at"),), time_zone="Europe/Berlin")

    assert slice_bounds(in_berlin, {"day": "2026-10-18"}) == (
        datetime(2026, 10, 17, 22, tzinfo=UTC),
        datetime(2026, 10, 18, 22, tzinfo=UTC),
    )


def test_the_day_clocks_go_back_lasts_25_hours():
    in_london = Scheme((Field("day", "day", "ordered_at"),), time_zone="Europe/London")

    starts_at, ends_at = slice_bounds(in_london, {"day": "2026-10-25"})

    assert starts_at is not None and ends_at is not None and ends_at - starts_at == timedelta(hours=25)


def test_the_day_clocks_go_forward_lasts_23_hours():
    in_london = Scheme((Field("day", "day", "ordered_at"),), time_zone="Europe/London")

    starts_at, ends_at = slice_bounds(in_london, {"day": "2026-03-29"})

    assert starts_at is not None and ends_at is not None and ends_at - starts_at == timedelta(hours=23)


def test_a_month_runs_from_its_first_local_midnight_to_the_next_months():
    in_london = Scheme((Field("month", "month", "ordered_at"),), time_zone="Europe/London")

    assert slice_bounds(in_london, {"month": "2026-12"}) == (
        datetime(2026, 12, 1, tzinfo=UTC),
        datetime(2027, 1, 1, tzinfo=UTC),
    )


def test_a_slice_with_no_time_field_has_no_bounds():
    assert slice_bounds(Scheme((Field("shop", "value", "shop"),)), {"shop": 12}) == (None, None)


# -- the business name ----------------------------------------------------------------------------


def test_a_slice_is_named_by_its_fields_in_order():
    assert business_name(BY_SHOP_AND_DAY, {"shop": 12, "day": "2026-10-18"}) == "Shop 12 · 18 Oct 2026"


def test_a_month_is_named_by_its_month_and_year():
    assert business_name(Scheme((Field("month", "month", "ordered_at"),)), {"month": "2026-10"}) == "Oct 2026"


def test_a_bucket_is_named_with_the_count_of_buckets():
    assert business_name(Scheme((Field("bucket", "bucket", buckets=32),)), {"bucket": 7}) == "Bucket 7 of 32"


def test_a_fields_name_is_capitalised_with_its_underscores_as_spaces():
    scheme = Scheme((Field("sales_region", "value", "sales_region"),))

    assert business_name(scheme, {"sales_region": "north"}) == "Sales region north"


def test_a_label_replaces_the_fields_name_and_value():
    labels = {"shop": "Harbour Street"}

    assert business_name(BY_SHOP_AND_DAY, {"shop": 12, "day": "2026-10-18"}, labels) == "Harbour Street · 18 Oct 2026"


def test_a_dataset_with_no_scheme_names_its_slice_all():
    assert business_name(Scheme(), {}) == "All"


# -- the whole slice of a split dataset (several-triggers, design decisions 3 and 4) --------------------


def test_the_whole_slice_of_a_split_dataset_is_named_all():
    assert business_name(BY_SHOP_AND_DAY, {}) == "All"


def test_the_whole_slice_is_named_all_whatever_its_labels():
    assert business_name(BY_SHOP_AND_DAY, {}, {"shop": "Harbour Street"}) == "All"


def test_the_whole_slice_of_a_split_by_day_has_no_bounds():
    assert slice_bounds(BY_SHOP_AND_DAY, {}) == (None, None)


def test_a_key_alone_in_a_split_by_a_field_is_kept_in_the_whole_slice():
    assert slice_of_key(BY_SHOP_AND_DAY, "1002") == {}


def test_a_key_alone_is_kept_in_its_bucket():
    assert slice_of_key(BY_BUCKET, "1002") == slice_of(BY_BUCKET, "1002")
