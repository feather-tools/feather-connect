"""The POS sales posting: a POS's bills, each with its lines, posted to the ERP and kept in two databases.

One flow, `sales-posting`, every 5 minutes unless an operator sets another, reads the dataset
`bills` from the POS by what changed since the last read, and sends each bill along three routes,
each with its own mapping:

- `sales-to-erp` posts it to the ERP as a sale (`PUT /api/sales/{bill}`, `sale`). A sale whose
  total is more than 10,000 waits until an approver approves it: the rule `large-sale`, which an
  operator can change on the route's settings.
- `bills-to-postgres` writes it into the shop's Postgres table `bills`, one row with its lines as
  JSON (`bill_row`); the view `bill_lines` (sql/tables.sql) gives the lines one a row.
- `bills-to-duckdb` writes the same row into the sales report's DuckDB table `bills`; the view
  `sales_by_material` (sql/report.sql) is the report.

The connections are "pos" (read; OAuth2 with a refresh token), "erp" (write; OAuth2 with client
details), "shop-db" (Postgres) and "sales-report" (a DuckDB file, or MotherDuck): their values are in
fcon.toml and fcon.local.toml for a local run, and set by the operator on a server. A read by change
time sees no deletes, so a bill deleted in the POS stays posted.
"""

from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import cast

import fcon_connector_http as http
import fcon_sdk as fc
from fcon_connector_duckdb import package as duckdb
from fcon_connector_postgres import package as postgres

POS_CONNECTION, ERP_CONNECTION = "pos", "erp"
SHOP_CONNECTION, REPORT_CONNECTION = "shop-db", "sales-report"
SCHEDULE = "every 5m"  # the code's default: an operator changes it, and clears it back, in the catalog
LOOK_BACK = timedelta(minutes=10)  # each read starts again this long before the last change it saw
PAGE_SIZE = 200  # the most records the POS gives in a page
SALES_TO_ERP, BILLS_TO_POSTGRES, BILLS_TO_DUCKDB = "sales-to-erp", "bills-to-postgres", "bills-to-duckdb"
# A sale over this total waits for an approver before it is posted; the route's setting `rule.large-sale`.
LARGE_SALE_RULE = "total > 10000"
SALE_LINE_FIELDS = ("line", "material", "quantity", "price", "amount")  # what the ERP takes of a bill's line

bills = fc.Dataset(
    "bills",
    source=http.package.stream(
        "records",
        connection=POS_CONNECTION,
        path="/api/bills",
        records="bills",
        key="bill",
        pages=http.PageNumber("page", size=PAGE_SIZE, size_param="per_page"),
        changed=http.ChangedSince("changed_since", field="changed_at"),
        overlap=LOOK_BACK,
    ),
)

sales_to_erp = fc.Route(
    http.package.operation(
        "records",
        connection=ERP_CONNECTION,
        key="bill",
        set=http.Call("PUT", "/api/sales/{key}"),
        repeat=http.SetById(),
    ),
    name=SALES_TO_ERP,
    approval=fc.Approval(rules={"large-sale": LARGE_SALE_RULE}),
)
bills_to_postgres = fc.Route(
    postgres.operation("upsert", connection=SHOP_CONNECTION, table="bills", key="bill"), name=BILLS_TO_POSTGRES
)
bills_to_duckdb = fc.Route(
    duckdb.operation("upsert", connection=REPORT_CONNECTION, table="bills", key="bill"), name=BILLS_TO_DUCKDB
)

sales_posting = fc.Flow(
    "sales-posting", bills, to=[sales_to_erp, bills_to_postgres, bills_to_duckdb], schedule=SCHEDULE
)


def _lines(bill: Mapping[str, object]) -> list[Mapping[str, object]]:
    """The bill's lines as the POS gives them."""
    return cast(list[Mapping[str, object]], bill.get("lines") or [])


def sale(bill: Mapping[str, object]) -> dict[str, object]:
    """The POS's bill as the ERP takes a sale: its number, time, currency and total, and each line without its name."""
    return {
        "bill": bill.get("bill"),
        "sold_at": bill.get("sold_at"),
        "currency": bill.get("currency"),
        "total": bill.get("total"),
        "lines": [{field: line.get(field) for field in SALE_LINE_FIELDS} for line in _lines(bill)],
    }


def bill_row(bill: Mapping[str, object]) -> dict[str, object]:
    """The POS's bill as one row of a database's table `bills`: its time a time, its total a decimal, its lines as JSON."""
    return {
        "bill": bill.get("bill"),
        "sold_at": datetime.fromisoformat(str(bill.get("sold_at"))),
        "currency": bill.get("currency"),
        "total": Decimal(str(bill.get("total"))),
        "lines": [dict(line) for line in _lines(bill)],
    }


def _with_record(change: fc.Change, shape: Callable[[Mapping[str, object]], dict[str, object]]) -> fc.Change:
    """The change with its record reshaped by `shape`; a delete as it is."""
    if change.record is None:
        return change
    return replace(change, record=shape(change.record))


@sales_to_erp.transform
def _send_sale(change: fc.Change, ctx: fc.Context) -> fc.Change:
    """The bill as the ERP's sale."""
    return _with_record(change, sale)


@bills_to_postgres.transform
def _send_shop_row(change: fc.Change, ctx: fc.Context) -> fc.Change:
    """The bill as the shop's row."""
    return _with_record(change, bill_row)


@bills_to_duckdb.transform
def _send_report_row(change: fc.Change, ctx: fc.Context) -> fc.Change:
    """The bill as the sales report's row."""
    return _with_record(change, bill_row)
