"""The invoices POS 1 serves: their kind and maker, and a program's read of them (design decision 6).

Invoices are the kit's entries of the kind `invoices`, keyed by a whole-number `invoice_id` that is
served as text, as POS 1 serves ids. A read names the time since which it wants the invoices
changed, a page and a page's size; it gets them oldest change first then by id, each with its
`last_modified_time`, the kit's change time (`state.changed_at`, read under the state's lock):
the same time the read since a time goes by, and after a reset the reset's time for the starting
invoices. Like POS 1, the read serves no deletions: a deleted invoice is simply no longer served.
A program also reads one invoice alone (decision 8), found among the invoices served; its line
items are lines.py's.
"""

import random
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from fcon_simulator.kit import Entry, EntryKind, Field, Refusal, SystemState, parse_time
from fcon_simulator.pos.answers import NO_SUCH_INVOICE, PosRefusal, invalid

STARTING_INVOICES = 5  # in starting_set.json, ids 460000000000001 to 460000000000005
FIRST_INVOICE_ID = 460000000000001  # the POS's ids are long whole numbers; these are made up
MADE_DATES_FROM = date(2027, 1, 1)  # made dates start here, not today, so a run repeats (R13.9)
CUSTOMER_NAMES = ("Asha", "Ravi", "Meena", "Kiran", "Arjun", "Divya")
CUSTOMER_TRADES = ("Traders", "Stores", "Cafe", "Bakery", "Textiles", "Sweets")
STATUSES = ("draft", "sent", "paid", "overdue", "void")
MAX_PER_PAGE = 200  # the POS's largest page, and the size of a page when the read names none
PAGE_NUMBER = re.compile(r"[0-9]{1,9}")  # a page or a page's size: ASCII digits, so int() cannot fail


def make_invoice(rng: random.Random, number: int) -> dict[str, object]:
    """A new invoice for automatic mode, the `number`th made: numbered after the starting five, from `rng`."""
    return {
        "invoice_id": FIRST_INVOICE_ID + STARTING_INVOICES - 1 + number,
        "invoice_number": f"INV-{STARTING_INVOICES + number:06d}",
        "date": (MADE_DATES_FROM + timedelta(days=rng.randint(0, 365))).isoformat(),
        "customer_name": f"{rng.choice(CUSTOMER_NAMES)} {rng.choice(CUSTOMER_TRADES)}",
        "total": f"{rng.randint(100, 500_000) / 100:.2f}",
        "currency_code": "INR",
        "status": rng.choice(STATUSES),
    }


INVOICES = EntryKind(
    name="invoices",
    label="Invoices",
    key="invoice_id",
    fields=(
        Field("invoice_id", "Invoice ID", kind="integer"),
        Field("invoice_number", "Invoice number"),
        Field("date", "Date", kind="date"),
        Field("customer_name", "Customer"),
        Field("total", "Total", kind="decimal"),
        Field("currency_code", "Currency"),
        Field("status", "Status"),
    ),
    maker=make_invoice,
)


@dataclass(frozen=True)
class InvoicesQuery:
    """What a read asks of the invoices: those changed since when (all when None), which page, how many to a page."""

    changed_since: datetime | None
    page: int
    per_page: int


def invoices_query(last_modified_time: str | None, page: str | None, per_page: str | None) -> InvoicesQuery:
    """The read's query, checked; a value POS 1 cannot use is refused, naming it (400, code 1001)."""
    changed_since = None
    if last_modified_time is not None:
        try:
            changed_since = parse_time(last_modified_time)
        except Refusal:
            raise invalid("last_modified_time") from None
    return InvoicesQuery(
        changed_since,
        _page_number("page", page, default=1, highest=10**9 - 1),
        _page_number("per_page", per_page, default=MAX_PER_PAGE, highest=MAX_PER_PAGE),
    )


def _page_number(name: str, text: str | None, *, default: int, highest: int) -> int:
    """The whole number from 1 to `highest` that `text` holds, `default` when it is None, else refused."""
    if text is None:
        return default
    if not PAGE_NUMBER.fullmatch(text) or not 1 <= int(text) <= highest:
        raise invalid(name)
    return int(text)


def invoices_page(state: SystemState, query: InvoicesQuery) -> dict[str, object]:
    """The page of invoices `query` asks for, as POS 1 serves it, with its `page_context`.

    The kit's data faults apply (`state.served`). Pages are counted on the invoices as they stand,
    so a list that changes between two reads may skip or repeat one, as the POS's does.
    """
    with state.lock:
        served = state.served(INVOICES.name, changed_since=query.changed_since)
        dated = [(state.changed_at(INVOICES.name, str(invoice["invoice_id"])), invoice) for invoice in served]
    dated.sort(key=lambda one: (one[0], int(one[1]["invoice_id"])))
    start = (query.page - 1) * query.per_page
    shown = dated[start : start + query.per_page]
    return {
        "invoices": [as_served(invoice, changed_at) for changed_at, invoice in shown],
        "page_context": {
            "page": query.page,
            "per_page": query.per_page,
            "has_more_page": len(dated) > start + query.per_page,
        },
    }


def one_invoice(state: SystemState, invoice_id: str) -> dict[str, object]:
    """The invoice `invoice_id` as POS 1 serves it alone, the kit's data faults on as for the list.

    Refused (404, code 1002) when it is not among the invoices served: unknown, deleted, or held
    back while late rows are on.
    """
    with state.lock:
        for invoice in state.served(INVOICES.name):
            if str(invoice["invoice_id"]) == invoice_id:
                return as_served(invoice, state.changed_at(INVOICES.name, invoice_id))
    raise PosRefusal(404, NO_SUCH_INVOICE, "Invoice does not exist.")


def as_served(invoice: Entry, changed_at: datetime) -> dict[str, object]:
    """An invoice as POS 1 serves it: its id as text, its total as a number, and when it last changed."""
    return {
        **invoice,
        "invoice_id": str(invoice["invoice_id"]),
        "total": float(invoice["total"]),
        "last_modified_time": changed_at.isoformat(),
    }
