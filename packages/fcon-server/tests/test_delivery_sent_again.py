"""A record rejected before waits for approval again when someone sends it again (approval-gate, design decision 7).

Its set-aside row, and that of any record sent again, is closed as replaced once its change waits, so
it is never left retrying. Orders are delivered through `gate_kit`'s host, `Shop`.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from uuid import UUID

import pytest
from gate_kit import (
    PRICE_MOVES,
    NewRoute,
    Shop,
    approve,
    deliver,
    deliver_all,
    kept_changes,
    new_route,
    prices,
    reject,
    resend_all,
    waiting,
)
from server_kit import Ledger, an_order

from fcon_sdk.changes import Change
from fcon_sdk.core.keys import change_id
from fcon_server.delivery import set_aside
from fcon_server.delivery.gate import REJECTED_BEFORE
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

pytestmark = pytest.mark.database

type SetSetting = Callable[[Context, UUID, str, str], None]


@pytest.fixture
def route(store: Store, tenant: Context) -> NewRoute:
    return new_route(store, tenant)


@dataclass(frozen=True)
class Row:
    reason_kind: str
    state: str


def set_aside_rows(route: Ledger) -> list[tuple[str, str]]:
    query = """SELECT reason_kind, state FROM fcon.set_aside_record
        WHERE tenant_id = %(tenant_id)s AND route_id = %(id)s ORDER BY created_at, id"""
    return [
        (row.reason_kind, row.state) for row in route.run(lambda tx: tx.fetch_all(Row, query, {"id": route.route_id}))
    ]


def sent_again_after_rejection(route: NewRoute, set_setting: SetSetting, mode: str) -> tuple[Shop, Ledger]:
    """A route whose change of order 1001 was rejected, then sent again under this mode."""
    shop, prices_out = Shop(has={"1001#0": {"amount": "100.00"}}), route(PRICE_MOVES)
    deliver(prices_out, shop, *prices(o1001="200.00"))
    reject(prices_out)
    set_setting(prices_out.tenant, prices_out.route_id, "approval", mode)
    resend_all(prices_out)
    deliver_all(prices_out, shop)
    return shop, prices_out


@pytest.mark.parametrize("mode", ["never", "watch", "exceptions", "every-record"])
def test_a_rejected_record_sent_again_waits_whatever_the_mode_saying_so(
    route: NewRoute, set_setting: SetSetting, mode: str
):
    shop, prices_out = sent_again_after_rejection(route, set_setting, mode)

    assert (shop.got, [key for key, _ in waiting(prices_out)]) == ([], ["1001"])
    assert [each.why for each in kept_changes(prices_out)] == [REJECTED_BEFORE]


def test_the_set_aside_row_of_a_rejected_record_is_replaced_once_it_waits_again(
    route: NewRoute, set_setting: SetSetting
):
    _, prices_out = sent_again_after_rejection(route, set_setting, "never")

    assert set_aside_rows(prices_out) == [("rejected", "replaced")]


def test_a_rejected_record_goes_once_approved_after_all(route: NewRoute, set_setting: SetSetting):
    shop, prices_out = sent_again_after_rejection(route, set_setting, "never")

    approve(prices_out)
    deliver_all(prices_out, shop)

    assert (shop.got, waiting(prices_out)) == ([("upsert", "1001")], [])


def test_a_record_rejected_twice_is_set_aside_once_more(route: NewRoute, set_setting: SetSetting):
    _, prices_out = sent_again_after_rejection(route, set_setting, "never")

    reject(prices_out)

    assert set_aside_rows(prices_out) == [("rejected", "replaced"), ("rejected", "open")]


def test_a_refused_record_sent_again_is_judged_like_any_other(route: NewRoute):
    shop, prices_out = Shop(refuses={"1001"}), route({"approval-rule.low": "amount below 1.00"})
    deliver(prices_out, shop, an_order(1001))
    shop.refuses.clear()

    resend_all(prices_out)
    deliver_all(prices_out, shop)

    assert (waiting(prices_out), set_aside_rows(prices_out)) == ([], [("refused", "resolved")])


def test_the_set_aside_row_of_a_refused_record_is_replaced_once_a_rule_holds_it(
    route: NewRoute, set_setting: SetSetting
):
    shop, prices_out = Shop(refuses={"1001"}), route({"approval": "never"})
    deliver(prices_out, shop, an_order(1001))
    set_setting(prices_out.tenant, prices_out.route_id, "approval", "every-record")

    resend_all(prices_out)
    deliver_all(prices_out, shop)

    assert (len(waiting(prices_out)), set_aside_rows(prices_out)) == (1, [("refused", "replaced")])


def test_the_set_aside_row_of_a_record_sent_again_is_replaced_once_it_waits_behind_another(route: NewRoute):
    def lines(change: Change) -> list[Change]:
        return [
            replace(change, change_id=change_id(change.key, n), key=f"{change.key}-{n}", record={"amount": amount})
            for n, amount in enumerate(("0.50", "5.00"))
        ]

    shop, orders = Shop(shape_of=lines, refuses={"1001-1"}), route({"approval-rule.low": "amount below 1.00"})
    deliver(orders, shop, an_order(1001))
    assert (len(waiting(orders)), set_aside_rows(orders)) == (1, [("refused", "open")])

    resend_all(orders)
    deliver_all(orders, shop)

    assert (len(waiting(orders)), set_aside_rows(orders)) == (2, [("refused", "replaced")])


def test_a_record_sent_again_is_left_retrying_while_only_another_of_its_delivery_waits(route: NewRoute):
    shop, prices_out = Shop(refuses={"1001"}), route({"approval": "never"})
    deliver(prices_out, shop, an_order(1001))
    resend_all(prices_out)
    resent = prices_out.deliveries()[-1]

    prices_out.run(lambda tx: set_aside.replace_retried(tx, resent, {"1002"}))

    assert set_aside_rows(prices_out) == [("refused", "retrying")]
