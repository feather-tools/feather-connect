"""Flows that wait for another package's data (R2.20; package-switch, design decision 5).

`FlowFacts.of` reads what a flow's definition says it produces and waits for; `unready` finds each
switched-on flow left waiting for another package's dataset whose producing flow is off or gone.
"""

from fcon_server.catalog.waiting import FlowFacts, Unready, unready

FEED = FlowFacts("stock-flows.stock-feed", "stock-flows", is_on=True, produces="stock-flows.stock", waits_for=())
ORDERS = FlowFacts(
    "shop-flows.orders-sync", "shop-flows", is_on=True, produces="shop-flows.orders", waits_for=("stock-flows.stock",)
)


def off(flow: FlowFacts) -> FlowFacts:
    return FlowFacts(flow.name, flow.package, False, flow.produces, flow.waits_for)


def test_a_flows_facts_come_from_its_definition():
    definition = {
        "name": "shop-flows.orders-sync",
        "dataset": "shop-flows.orders",
        "ready": {"datasets": [{"dataset": "stock-flows.stock", "route": None}], "period": "day"},
    }

    assert FlowFacts.of("shop-flows.orders-sync", "shop-flows", True, definition) == ORDERS


def test_a_flow_that_waits_for_nothing_has_no_waits():
    facts = FlowFacts.of("stock-flows.stock-feed", "stock-flows", True, {"dataset": "stock-flows.stock"})

    assert facts == FEED


def test_a_flow_waiting_for_an_on_flow_is_ready():
    assert unready([FEED, ORDERS], gone=[]) == []


def test_a_flow_waiting_for_an_off_flow_of_another_package_is_unready():
    assert unready([off(FEED), ORDERS], gone=[]) == [Unready(ORDERS, off(FEED), is_gone=False)]


def test_a_flow_waiting_for_a_flow_that_is_gone_is_unready():
    assert unready([ORDERS], gone=[FEED]) == [Unready(ORDERS, FEED, is_gone=True)]


def test_an_off_flow_waits_for_nothing():
    assert unready([off(FEED), off(ORDERS)], gone=[]) == []


def test_a_dataset_no_flow_produces_is_not_waited_on_a_flow():
    assert unready([ORDERS], gone=[]) == []


def test_a_flow_of_the_same_package_is_left_to_its_developer():
    same = FlowFacts("shop-flows.stock-feed", "shop-flows", False, "stock-flows.stock", ())

    assert unready([same, ORDERS], gone=[]) == []


def test_one_producer_on_is_enough():
    other = FlowFacts("more-flows.stock-feed", "more-flows", True, "stock-flows.stock", ())

    assert unready([off(FEED), other, ORDERS], gone=[]) == []


def test_an_unready_flow_says_which_flow_and_why():
    assert Unready(ORDERS, off(FEED), is_gone=False).problem() == (
        "shop-flows.orders-sync waits for the data of stock-flows.stock-feed, which is off"
    )
    assert Unready(ORDERS, FEED, is_gone=True).problem() == (
        "shop-flows.orders-sync waits for the data of stock-flows.stock-feed, which the new version no longer has"
    )
