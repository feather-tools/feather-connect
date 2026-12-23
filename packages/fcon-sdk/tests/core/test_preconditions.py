"""Which of a route's preconditions say a person must approve a piece (`fcon_sdk.core.preconditions`; approval-gate, decision 1)."""

import logging

import pytest

import fcon_sdk as fc
from fcon_sdk.core.preconditions import declared, saying_yes


def clearance_items(change: fc.Change) -> bool:
    return (change.record or {})["category"] == "clearance"


def big_orders(change: fc.Change) -> object:
    return (change.record or {}).get("units")  # a count says yes, 0 and nothing say no


def item(**record: object) -> fc.Change:
    return fc.Change("1#0", "upsert", "1", record, "idem")


@pytest.fixture
def route(crm: fc.Destination) -> fc.Route:
    route = fc.Route(crm)
    route.needs_approval(clearance_items)
    route.needs_approval(big_orders)
    return route


@pytest.mark.parametrize(
    ("record", "names"),
    [
        ({"category": "clearance", "units": 40}, {"clearance-items", "big-orders"}),
        ({"category": "dairy", "units": 40}, {"big-orders"}),
        ({"category": "dairy", "units": 0}, set[str]()),
    ],
    ids=["both", "one", "none"],
)
def test_each_that_is_true_is_named(route: fc.Route, ctx: fc.Context, record: dict[str, object], names: set[str]):
    asked = declared(route, ["clearance-items", "big-orders"])

    assert saying_yes(asked, item(**record), ctx) == names


def test_only_those_asked_for_are_run(route: fc.Route, ctx: fc.Context):
    assert saying_yes(declared(route, ["big-orders"]), item(units=1), ctx) == {"big-orders"}  # no category: no error


def test_one_the_route_does_not_have_is_refused_saying_what_to_do(route: fc.Route):
    with pytest.raises(fc.FlowCodeError) as refused:
        declared(route, ["big-orders", "imports"])

    assert (refused.value.code, refused.value.fix) == (
        "precondition-not-declared",
        "Install the package version that declares it, or switch the rule off: approval-rule.imports.",
    )


def test_one_that_raises_is_logged_by_its_kind_and_raised(
    route: fc.Route, ctx: fc.Context, caplog: pytest.LogCaptureFixture
):
    with pytest.raises(KeyError):
        saying_yes(declared(route, ["clearance-items"]), item(sku="A-1"), ctx)

    assert [(each.levelno, each.getMessage()) for each in caplog.records] == [
        (logging.WARNING, "the precondition clearance-items failed with KeyError")
    ]
