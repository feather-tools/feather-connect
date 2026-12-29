"""POS 1's bills as a program reads them: each with its lines, its total and its change time (design decision 4).

A bill's lines are the bill lines naming it, by line number; a line's amount is its quantity times
its price, and the bill's total the sum of its lines' amounts. A bill no line names is not rung
up yet, so it is not served: a program would post an empty sale, which ERP 1 refuses. A bill counts as changed when it
or one of its lines is added, changed or deleted: `BillTimes` hears each line's change and keeps,
with the state (`state.keep`, so it lasts across a restart), when each bill's lines last changed.
"""

from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal
from typing import cast
from weakref import WeakKeyDictionary

from fcon_simulator.json_api import time_text
from fcon_simulator.kit import Change, Entry, NotFound, SystemState

TOUCHED = "bill-lines-changed"  # the name the times a bill's lines last changed are kept under
CENTS = Decimal("0.01")

_times: WeakKeyDictionary[SystemState, BillTimes] = WeakKeyDictionary()


def bill_times(state: SystemState) -> BillTimes:
    """The state's one `BillTimes`, made at the first ask, so its listeners are added once whatever the apps built on it."""
    with state.lock:
        times = _times.get(state)
        if times is None:
            times = _times[state] = BillTimes(state)
        return times


class BillTimes:
    """When each bill last changed, its lines' changes counted: hears every change to a line or a bill."""

    def __init__(self, state: SystemState) -> None:
        self.state = state
        with state.lock:
            self._bill_of: dict[str, str] = {}  # each line's bill, to touch the bill a line leaves
            self._learn_lines()
            state.change_listeners.append(self._heard)
            state.reset_listeners.append(self._learn_lines)

    def changed_at_each(self, bills: Iterable[str]) -> list[datetime]:
        """When each of `bills` or one of its lines last changed (the state's lock is held by the caller or taken here).

        The times kept of the lines are read once for them all, not once per bill.
        """
        with self.state.lock:
            touched = self.state.kept(TOUCHED)
            return [self._changed_at(bill, touched.get(bill)) for bill in bills]

    def _changed_at(self, bill: str, touched: object) -> datetime:
        """When `bill` last changed, or its lines did at `touched` (a kept time, None when they have not)."""
        own = self.state.changed_at("bills", bill)
        return max(own, datetime.fromisoformat(cast(str, touched))) if touched is not None else own

    def _learn_lines(self) -> None:
        """Note which bill each line names, as the state holds them now (made, taken up or reset)."""
        self._bill_of = {str(line["line_id"]): str(line["bill"]) for line in self.state.entries("bill-lines")}

    def _heard(self, change: Change) -> None:
        """Note a line's change as its bill's (both bills', for a line moved), and forget a bill deleted."""
        if change.kind == "bills":
            if change.what == "deleted":
                self.state.forget(TOUCHED, change.key)
            return
        bills = {self._bill_of.pop(change.key, None)}
        if change.entry is not None:
            self._bill_of[change.key] = str(change.entry["bill"])
            bills.add(self._bill_of[change.key])
        for bill in bills - {None}:
            self.state.keep(TOUCHED, cast(str, bill), change.at.isoformat())


def served_bills(state: SystemState, changed_since: datetime | None) -> list[dict[str, object]]:
    """The bills a program reads, changed since a time, each with its lines: oldest change first, then by bill.

    A bill without lines is left out.

    Served through the kit, so manual edits, automatic mode and the data faults apply to the bills.
    """
    times = bill_times(state)
    with state.lock:
        lines = _lines_by_bill(state)
        bills = [bill for bill in state.served("bills") if str(bill["bill"]) in lines]
        dated = list(zip(times.changed_at_each(str(bill["bill"]) for bill in bills), bills, strict=True))
    chosen = [(at, bill) for at, bill in dated if changed_since is None or at > changed_since]
    chosen.sort(key=lambda pair: pair[0])  # stable: bills changed at the same time stay in bill order
    return [bill_record(bill, lines[str(bill["bill"])], at) for at, bill in chosen]


def one_bill(state: SystemState, bill: str) -> dict[str, object]:
    """The bill numbered `bill` as a program reads it alone, with its lines; NotFound when it is not served or has none."""
    times = bill_times(state)
    with state.lock:
        served = state.served_one("bills", bill)
        lines = _lines_by_bill(state)
        if bill not in lines:
            raise NotFound(f"{state.served_kind('bills').label} hold no {bill!r}.")
        return bill_record(served, lines[bill], times.changed_at_each([bill])[0])


def bill_record(bill: Entry, lines: list[Entry], changed_at: datetime) -> dict[str, object]:
    """A bill as served: its fields, its total, when it last changed, and its lines by line number with their amounts."""
    shown = [
        {
            "line": line["line"],
            "material": line["material"],
            "name": line["name"],
            "quantity": line["quantity"],
            "price": line["price"],
            "amount": str((int(line["quantity"]) * Decimal(str(line["price"]))).quantize(CENTS)),
        }
        for line in sorted(lines, key=lambda line: int(line["line"]))
    ]
    total = sum((Decimal(str(line["amount"])) for line in shown), Decimal("0.00"))
    return {**bill, "total": str(total), "changed_at": time_text(changed_at), "lines": shown}


def _lines_by_bill(state: SystemState) -> defaultdict[str, list[Entry]]:
    """Every bill line the state holds, by the bill it names."""
    lines: defaultdict[str, list[Entry]] = defaultdict(list)
    for line in state.entries("bill-lines"):
        lines[str(line["bill"])].append(line)
    return lines
