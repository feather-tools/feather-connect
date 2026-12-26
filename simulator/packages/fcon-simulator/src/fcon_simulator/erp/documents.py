"""ERP 1's posted documents: sales orders and material documents, and their items (decision 10, A9, A10).

A document's header is a served kind, one data tab on the control page, held, versioned and read
like a product (`sales-orders`, `material-documents`); its items are received kinds, one entry per
item a program posted, numbered as they come (`sales-order-items`, `material-document-items`), so
the page shows them among what ERP 1 was sent, and so are a sales order item's pricing conditions
(`sales-order-item-prices`). A material document keeps the reference document it was posted with,
if any (sap-s4-cpi-writes, design decision 9). Fields are named as the ERP's APIs name them.

Numbers: a posted document gets the next number of its posting range (sales orders from
1000000001, material documents from 4900000001); one made in automatic mode the next of its own
range (1100000001, 4910000001), as an ERP gives each kind of document a number range of its own. So a
made document, which has no items, never takes the number of a posted one deleted while its items
are kept. Automatic mode's makers make headers only: orders for made-up sold-to parties, goods
issues (code 03), both dated today on the system's clock.
"""

import random
from collections.abc import Iterable

from fcon_simulator.kit import EntryKind, Field, Making


class NumberRange:
    """A range of document numbers, `first` to `last`; the next is the one after the highest used in it."""

    def __init__(self, first: int, last: int) -> None:
        self.first = first
        self.last = last

    def next_after(self, used: Iterable[str]) -> str:
        """The number after the highest of `used` in the range (else `first`), as text."""
        numbers = [int(one) for one in used if one.isascii() and one.isdigit() and self.first <= int(one) <= self.last]
        return str(max(numbers) + 1) if numbers else str(self.first)


POSTED_ORDERS = NumberRange(1_000_000_001, 1_099_999_999)
MADE_ORDERS = NumberRange(1_100_000_001, 1_199_999_999)
POSTED_DOCUMENTS = NumberRange(4_900_000_001, 4_909_999_999)
MADE_DOCUMENTS = NumberRange(4_910_000_001, 4_919_999_999)
SOLD_TO_PARTIES = ("10100001", "10100002", "10100003", "10100004", "10100005")  # made up
GOODS_ISSUE = "03"  # the ERP's goods movement code for a goods issue


def make_sales_order(rng: random.Random, number: int, making: Making) -> dict[str, object]:
    """A sales order without items, numbered in the made range, for a made-up sold-to party, dated today."""
    return {
        "SalesOrder": MADE_ORDERS.next_after(making.held[SALES_ORDERS.name]),
        "SalesOrderType": "OR",
        "SalesOrganization": "1010",
        "DistributionChannel": "10",
        "OrganizationDivision": "00",
        "SoldToParty": rng.choice(SOLD_TO_PARTIES),
        "PurchaseOrderByCustomer": f"MADE-{number:06d}",
        "SalesOrderDate": making.today.isoformat(),
    }


def make_material_document(_rng: random.Random, _number: int, making: Making) -> dict[str, object]:
    """A goods issue without items, numbered in the made range, posted today."""
    return {
        "MaterialDocument": MADE_DOCUMENTS.next_after(making.held[MATERIAL_DOCUMENTS.name]),
        "MaterialDocumentYear": str(making.today.year),
        "GoodsMovementCode": GOODS_ISSUE,
        "PostingDate": making.today.isoformat(),
    }


SALES_ORDERS = EntryKind(
    name="sales-orders",
    label="Sales orders",
    key="SalesOrder",
    fields=(
        Field("SalesOrder", "Sales order"),
        Field("SalesOrderType", "Order type"),
        Field("SalesOrganization", "Sales organization"),
        Field("DistributionChannel", "Distribution channel"),
        Field("OrganizationDivision", "Division"),
        Field("SoldToParty", "Sold-to party"),
        Field("PurchaseOrderByCustomer", "Customer reference"),
        Field("SalesOrderDate", "Order date", kind="date"),
    ),
    seeing_maker=make_sales_order,
)
MATERIAL_DOCUMENTS = EntryKind(
    name="material-documents",
    label="Material documents",
    key="MaterialDocument",
    fields=(
        Field("MaterialDocument", "Material document"),
        Field("MaterialDocumentYear", "Year"),
        Field("GoodsMovementCode", "Movement code"),
        Field("PostingDate", "Posting date", kind="date"),
        Field("ReferenceDocument", "Reference document", optional=True),
    ),
    seeing_maker=make_material_document,
)
SALES_ORDER_ITEMS = EntryKind(
    name="sales-order-items",
    label="Sales order items",
    key="number",
    fields=(
        Field("number", "No.", kind="integer"),
        Field("SalesOrder", "Sales order"),
        Field("SalesOrderItem", "Item"),
        Field("Material", "Product"),
        Field("RequestedQuantity", "Quantity", kind="decimal", places=3),
        Field("RequestedQuantityUnit", "Unit"),
    ),
)
SALES_ORDER_ITEM_PRICES = EntryKind(  # each item's pricing conditions, as the item was posted with them
    name="sales-order-item-prices",
    label="Sales order item prices",
    key="number",
    fields=(
        Field("number", "No.", kind="integer"),
        Field("SalesOrder", "Sales order"),
        Field("SalesOrderItem", "Item"),
        Field("PricingProcedureCounter", "Condition"),
        Field("ConditionType", "Condition type"),
        Field("ConditionRateValue", "Rate", kind="decimal"),
        Field("ConditionCurrency", "Currency"),
    ),
)
MATERIAL_DOCUMENT_ITEMS = EntryKind(
    name="material-document-items",
    label="Material document items",
    key="number",
    fields=(
        Field("number", "No.", kind="integer"),
        Field("MaterialDocumentYear", "Year"),
        Field("MaterialDocument", "Material document"),
        Field("MaterialDocumentItem", "Item"),
        Field("Material", "Product"),
        Field("Plant", "Plant"),
        Field("StorageLocation", "Storage location"),
        Field("GoodsMovementType", "Movement type"),
        Field("QuantityInEntryUnit", "Quantity", kind="decimal", places=3),
        Field("EntryUnit", "Unit"),
    ),
)
