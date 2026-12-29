"""A sale a program posts to ERP 1, checked whole before it is kept (light-simulator, task 3.2; design Threats).

`take_sale` checks the body (a JSON object of known fields, the path's bill, a time, decimal
amounts, at least one line, each of known fields with a quantity above nought and its own line
number) and that ERP 1 holds every material a line names, then keeps the sale as the received kind
`sales` by its bill, and its lines as `sale-lines`, together. Posting the same bill again replaces
the sale and its lines whole: a line the earlier post had and this one has not is forgotten. A
sale it cannot take is refused whole, nothing kept.
"""

from collections.abc import Mapping
from typing import cast

from fcon_simulator.erp.kinds import SALE_LINES, SALES
from fcon_simulator.kit import MAX_ENTRIES, Entry, EntryKind, Field, Refusal, SystemState, parse_time

# A sale's line as a program posts it, checked with the kit's fields; kept as a SALE_LINES entry.
POSTED_LINE = EntryKind(
    name="posted-lines",
    label="Sale lines",
    key="line",
    fields=(
        Field("line", "Line", kind="integer"),
        Field("material", "Material"),
        Field("quantity", "Quantity", kind="integer"),
        Field("price", "Price", kind="decimal"),
        Field("amount", "Amount", kind="decimal"),
    ),
)


def take_sale(state: SystemState, bill: str, body: Mapping[str, object]) -> dict[str, object]:
    """Keep the sale `body` posts under `bill`, and give it back with its lines; Refusal (422) when it cannot be taken."""
    lines = _lines(body.get("lines"))
    sale = SALES.parse({**{name: value for name, value in body.items() if name != "lines"}, "lines": len(lines)})
    if sale["bill"] != bill:
        raise Refusal(f"The body's bill, {sale['bill']!r}, is not the address's {bill!r}.", "bill")
    parse_time(str(sale["sold_at"]))
    kept_lines = {f"{bill}-{line['line']}": {"bill": bill, **line} for line in lines}
    with state.changes():
        held = set(state.keys("materials"))
        unknown = sorted({str(line["material"]) for line in lines} - held)
        if unknown:
            raise Refusal(f"ERP 1 holds no material {', '.join(f'"{material}"' for material in unknown)}.", "material")
        others = [line for line in state.received(SALE_LINES.name) if line["bill"] != bill]
        if len(others) + len(kept_lines) > MAX_ENTRIES:
            raise Refusal(f"Sale lines are full: a simulated system holds at most {MAX_ENTRIES} of a kind.", "lines")
        state.receive(SALES.name, sale)
        _replace_lines(state, bill, kept_lines)
    return {**sale, "lines": lines}


def _replace_lines(state: SystemState, bill: str, kept_lines: Mapping[str, Entry]) -> None:
    """Keep `kept_lines` (by line id) as `bill`'s lines, forgetting each it had before that is not among them."""
    for line in state.received(SALE_LINES.name):
        if line["bill"] == bill and line["line_id"] not in kept_lines:
            state.forget_received(SALE_LINES.name, str(line["line_id"]))
    for line_id, line in kept_lines.items():
        state.receive(SALE_LINES.name, {"line_id": line_id, **line})


def _lines(given: object) -> list[Entry]:
    """The sale's lines, each checked; Refusal when there are none, or one cannot be taken or repeats a line number."""
    if not isinstance(given, list) or not given:
        raise Refusal("A sale needs its lines: a list of one or more.", "lines")
    lines: list[Entry] = []
    for line in cast(list[object], given):
        if not isinstance(line, dict):
            raise Refusal("Each line of a sale must be a JSON object.", "lines")
        checked = POSTED_LINE.parse(cast(dict[str, object], line))
        if int(checked["quantity"]) < 1:
            raise Refusal(f"Line {checked['line']}: the quantity must be 1 or more.", "quantity")
        if any(earlier["line"] == checked["line"] for earlier in lines):
            raise Refusal(f"Line {checked['line']} is given twice: each line of a sale has its own number.", "line")
        lines.append(checked)
    return lines
