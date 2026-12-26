"""Fault tests 11 and 15 (newest-version-wins, design decision 8): at a destination nothing changes.

Test 11 reads order 1001 into the hub through the worker's own paths (`fault_kit`), and sends the
orders' route `till`, whose rule holds an amount that moves more than 30%, as the approval gate's
tests do (`gate_kit`): a change waits for approval, and whatever brings a later one, it waits
behind. Test 15 pins today's rule that a delivery of an older commit, sent again later, leaves out
a record the route holds a newer commit of (`gate_kit`'s own route).
"""

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fault_kit import Background, Hub, open_hub, order
from gate_kit import NO_LIMITS, Shop, approve, deliver, deliver_all, new_route, resend_all
from server_kit import Ledger, an_order

from fcon_server.store.context import Context
from fcon_server.store.transaction import ConnectionSource, Store

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]

ORDER = 1001


@pytest.fixture
def hub(
    store: Store, store_source: ConnectionSource, tenant: Context, database_url: str, tmp_path: Path
) -> Iterator[Hub]:
    with open_hub(store, store_source, tenant, database_url, tmp_path) as opened:
        for setting, value in NO_LIMITS.items():
            opened.set("till", setting, value)
        yield opened


def amounts(shop: Shop, key: int = ORDER) -> list[object]:
    """The amount of each change of order `key` the till was sent, in order; "deleted" for a delete."""
    changes = [each for block in shop.written for each in block.changes if each.key == str(key)]
    return [(each.record or {}).get("amount") if each.op == "upsert" else "deleted" for each in changes]


def a_waiting_price(hub: Hub) -> tuple[Ledger, Shop]:
    """The till holds order 1001 at 100.00; its change to 200.00 waits for approval."""
    route = Ledger(hub.store, hub.tenant, hub.entry("orders"), hub.entry("till"))
    till = Shop(has={f"{ORDER}#0": {"amount": "100.00"}})
    hub.seal_order(ORDER, "new", amount="100.00")
    deliver_all(route, till)
    hub.seal_order(ORDER, "new", amount="200.00")
    deliver_all(route, till)
    return route, till


def by_a_comparison(hub: Hub) -> None:
    hub.shop.has({str(ORDER): order(ORDER, "new", amount="210.00")})
    hub.start_comparison()
    hub.run_until_quiet(hub.worker())


def by_an_event(hub: Hub) -> None:
    hub.seal_order(ORDER, "new", amount="210.00")


def by_a_question(hub: Hub) -> None:
    """A comparison lists 205.00, held back, while an event seals 210.00; not sure, the hub asks, and finds 220.00."""
    hub.shop.has({str(ORDER): order(ORDER, "new", amount="205.00")})
    hub.shop.hold("list")
    hub.start_comparison()
    hub.run_next(hub.worker(), "plan")
    reading: Background = hub.background(lambda: hub.run_next(hub.worker(), "read"))
    hub.shop.wait_asked("list")
    hub.shop.has({str(ORDER): order(ORDER, "new", amount="210.00")})
    hub.push(ORDER)
    hub.run_next(hub.worker(), "event-seal")
    hub.shop.has({str(ORDER): order(ORDER, "new", amount="220.00")})
    hub.shop.let_go("list")
    reading.join()
    hub.run_until_quiet(hub.worker())
    assert hub.questions(ORDER) == 1


def by_a_checked_delete(hub: Hub) -> None:
    hub.shop.has({"1002": order(1002, "new")})  # the shop no longer has 1001; its list isn't empty
    hub.seal_order(1002, "new")
    hub.start_comparison()
    hub.run_until_quiet(hub.worker())


BRINGERS: dict[str, Callable[[Hub], None]] = {
    "comparison": by_a_comparison,
    "event": by_an_event,
    "question": by_a_question,
    "checked-delete": by_a_checked_delete,
}
QUESTION_XFAIL = pytest.mark.xfail(strict=True, reason="task 3.9: events sealed beside a comparison; 3.8: asked again")
BROUGHT = [
    pytest.param(BRINGERS[name], id=name, marks=[QUESTION_XFAIL] if name == "question" else []) for name in BRINGERS
]


@pytest.mark.parametrize("bring", BROUGHT)
def test_11_a_later_change_of_a_record_waiting_for_approval_is_not_sent_before_the_decision(
    hub: Hub, bring: Callable[[Hub], None]
):
    route, till = a_waiting_price(hub)
    sent = len(amounts(till))

    bring(hub)
    deliver_all(route, till)

    assert amounts(till)[sent:] == []


@pytest.mark.parametrize("bring", BROUGHT)
def test_11_after_the_decision_the_newest_change_of_the_record_goes(hub: Hub, bring: Callable[[Hub], None]):
    route, till = a_waiting_price(hub)
    bring(hub)
    deliver_all(route, till)

    approve(route)
    deliver_all(route, till)

    assert amounts(till)[-1] == (hub.kept(ORDER) or {"amount": "deleted"})["amount"]


# 15. A route holds commit 6 of a record; a delivery of commit 5, retried later, leaves that record out.


def test_15_an_older_commit_sent_again_after_a_newer_one_went_leaves_the_record_out(store: Store, tenant: Context):
    route, till = new_route(store, tenant)(NO_LIMITS), Shop(refuses={"1001"})
    deliver(route, till, an_order(1001, amount="110.00"))  # refused: set aside on the route
    till.refuses.clear()
    deliver(route, till, an_order(1001, amount="200.00"))  # the route holds this newer commit

    resend_all(route)
    deliver_all(route, till)

    assert amounts(till) == ["110.00", "200.00"]  # 110.00 was refused once, and never sent again
