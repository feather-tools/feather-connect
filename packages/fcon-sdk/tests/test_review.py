"""What a route's changes are shown by on the approval pages: `Route(review=...)` (dashboard-pages, approvals)."""

from typing import Any

import pytest

import fcon_sdk as fc


def test_a_routes_review_names_its_title_and_the_fields_that_matter_most(crm: fc.Destination):
    route = fc.Route(crm, review=fc.Review(title="name", fields=["price", "department"]))

    assert route.review is not None
    assert route.review.as_json() == {"title": "name", "fields": ["price", "department"]}


def test_either_part_may_be_left_out():
    assert fc.Review(title="name").as_json() == {"title": "name", "fields": []}
    assert fc.Review(fields=("price",)).as_json() == {"title": None, "fields": ["price"]}


def test_every_rows_route_has_the_tables_review(crm: fc.Destination):
    rows = [fc.Slice("store-01", destination=crm), fc.Slice("store-02", destination=crm)]
    review = fc.Review(title="name")

    route = fc.Route(fc.Slices("store", rows), name="tills", review=review)

    assert [each.review for each in route.fanned_out()] == [review, review]


@pytest.mark.parametrize(
    "said",
    [
        {},
        {"title": ""},
        {"title": 3},
        {"title": "na\nme"},
        {"title": "x" * 201},
        {"fields": "price"},
        {"fields": 3},
        {"fields": [" "]},
        {"fields": ["price", 3]},
        {"fields": ["price", "price"]},
        {"fields": [f"field-{each}" for each in range(21)]},
    ],
    ids=str,
)
def test_a_review_that_names_no_fields_is_refused(said: Any):
    with pytest.raises(fc.FlowCodeError) as refused:
        fc.Review(**said)

    assert (refused.value.code, refused.value.where) == ("bad-review", "Review")


def test_a_review_of_another_type_is_refused_naming_the_route(crm: fc.Destination):
    with pytest.raises(fc.FlowCodeError) as refused:
        fc.Route(crm, name="tills", review={"title": "name"})  # type: ignore[arg-type]

    assert (refused.value.code, refused.value.where) == ("bad-review", "route tills")
