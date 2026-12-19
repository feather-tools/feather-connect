"""The line items of POS 1's invoices: what each sale sold (design decision 8, B7).

The module keeps them beside the invoices, by invoice id (`state.keep`, as "invoice-lines"), so
they are in the state file across a restart. The five starting invoices sell the five starting
items, the items a product feed creates from ERP 1's starting products (their SKUs), and are kept
again after each reset. Each invoice added gets one to MAX_LINES lines drawn from the system's
seeded random numbers, each a different item POS 1 holds (the starting items while it holds none);
a deleted invoice's lines are forgotten. `listen` sets this up once per state; `lines_of` gives an
invoice's lines as a program reads them. A line never changes, and nothing here touches a total.
"""

import weakref
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import cast

from fcon_simulator.kit import Change, SystemState
from fcon_simulator.pos.items import CENTS, current_items

KEPT = "invoice-lines"  # the name the lines are kept under in the system's state
MAX_LINES = 3  # lines of an invoice added
MAX_QUANTITY = 5  # of each item on a line of an invoice added
# The items the starting invoices sell: ERP 1's starting products by SKU, with the item_ids POS 1
# gives the first five items created after a reset (items.FIRST_ITEM_ID on), in that order.
STARTING_ITEMS: tuple[Mapping[str, str], ...] = (
    {"item_id": "460000000100001", "sku": "FG-1001", "name": "Espresso machine", "rate": "1000.00"},
    {"item_id": "460000000100002", "sku": "FG-1002", "name": "Coffee grinder", "rate": "405.00"},
    {"item_id": "460000000100003", "sku": "FG-1003", "name": "Milk frother", "rate": "199.50"},
    {"item_id": "460000000100004", "sku": "FG-1004", "name": "Water filter", "rate": "75.00"},
    {"item_id": "460000000100005", "sku": "FG-1005", "name": "Descaling kit", "rate": "125.00"},
)
# Each starting invoice's lines, as (the starting item's place above, quantity): they add up to its total.
STARTING_LINES: Mapping[str, tuple[tuple[int, int], ...]] = {
    "460000000000001": ((0, 1), (4, 2)),  # 1250.00
    "460000000000002": ((1, 1), (3, 1)),  # 480.00
    "460000000000003": ((0, 2), (2, 1)),  # 2199.50
    "460000000000004": ((3, 1),),  # 75.00
    "460000000000005": ((0, 3), (3, 8)),  # 3600.00
}
LISTENING: weakref.WeakSet[SystemState] = weakref.WeakSet()  # the states whose invoices are heard already


def listen(state: SystemState) -> None:
    """Keep the lines of `state`'s invoices from now on: once per state, however many apps are built on it.

    The starting lines are kept now when the state keeps none (a new state; one taken up from the
    state file keeps its own), and again after each reset.
    """
    if state in LISTENING:
        return
    LISTENING.add(state)
    state.change_listeners.append(lambda change: _heard(state, change))
    state.reset_listeners.append(lambda: _keep_starting_lines(state))
    with state.lock:
        if not state.kept(KEPT):
            _keep_starting_lines(state)


def lines_of(state: SystemState, invoice_id: str) -> list[dict[str, object]]:
    """The line items of the invoice `invoice_id`, as POS 1 serves them: rates and totals as numbers."""
    lines = cast(Sequence[Mapping[str, object]], state.kept(KEPT).get(invoice_id, []))
    return [{**line, "rate": float(str(line["rate"])), "item_total": float(str(line["item_total"]))} for line in lines]


def _heard(state: SystemState, change: Change) -> None:
    """Draw lines for an invoice added, and forget those of an invoice deleted (the lock is held).

    POS 1 serves invoices alone, so every change heard is an invoice's.
    """
    if change.what == "added":
        state.keep(KEPT, change.key, _drawn_lines(state))
    elif change.what == "deleted":
        state.forget(KEPT, change.key)


def _drawn_lines(state: SystemState) -> list[dict[str, object]]:
    """One to MAX_LINES lines, each a different item POS 1 holds (else a starting item), from the seed."""
    items: Sequence[Mapping[str, object]] = list(current_items(state).values()) or STARTING_ITEMS
    count = min(state.rng.randint(1, MAX_LINES), len(items))
    return [_line(item, state.rng.randint(1, MAX_QUANTITY)) for item in state.rng.sample(items, count)]


def _keep_starting_lines(state: SystemState) -> None:
    """Keep the starting invoices' lines (a new state, or after a reset)."""
    for invoice_id, lines in STARTING_LINES.items():
        state.keep(KEPT, invoice_id, [_line(STARTING_ITEMS[place], quantity) for place, quantity in lines])


def _line(item: Mapping[str, object], quantity: int) -> dict[str, object]:
    """A line selling `quantity` of `item` at its rate, as kept: the rate and the line's total as text."""
    rate = Decimal(str(item["rate"]))
    return {
        "item_id": str(item["item_id"]),
        "sku": str(item["sku"]),
        "name": str(item["name"]),
        "quantity": quantity,
        "rate": str(rate),
        "item_total": str((rate * quantity).quantize(CENTS)),
    }
