"""The stream "products": SAP's products with their name, barcodes, sales areas and tax (design decision 2).

Read from `API_PRODUCT_SRV`'s `A_Product`, its related records expanded, and kept in SAP's
names: `Product`, `ProductType`, `BaseUnit`, `ProductGroup`, `LastChangeDateTime`,
`ProductDescription` (in the connection's language, else None; `LastChangeDateTime` None too when
SAP gives none, for a product not changed since it was made), `Barcodes` (every one,
with its unit of measure and whether SAP marks it that unit's main one), `SalesAreas` (each with its sales status) and
`SalesTaxes`. A product is fetched by its number in a filter (`Product eq 'FG-1001'`), never in
the path, one call each; one SAP no longer has is `Deleted`.
"""

from collections.abc import Iterator, Sequence

from fcon_connector_sap_s4_cpi.odata import ODataClient, Row
from fcon_connector_sap_s4_cpi.paging import CHANGE_TIME, EntitySet
from fcon_connector_sap_s4_cpi.reading import SapSource, related, side_settings
from fcon_connector_sap_s4_cpi.values import literal, time_or_none
from fcon_sdk.changes import Block, Record
from fcon_sdk.connectors import Context
from fcon_sdk.values import Deleted

PATH = "sap/opu/odata/sap/API_PRODUCT_SRV/A_Product"
EXPAND = "to_Description,to_SalesDelivery,to_ProductSalesTax,to_ProductUnitsOfMeasure/to_InternationalArticleNumber"
PRODUCTS = EntitySet(PATH, "Product", expand=EXPAND)
API = "API_PRODUCT_SRV"  # the service whose $metadata names READS
READS = {  # every entity set the stream reads, its properties and navigations, which the self-check looks for
    "A_Product": ("Product", "ProductType", "BaseUnit", "ProductGroup", "LastChangeDateTime", "CreationDate", "to_Description",
                  "to_SalesDelivery", "to_ProductSalesTax", "to_ProductUnitsOfMeasure"),
    "A_ProductDescription": ("Language", "ProductDescription"),
    "A_ProductSalesDelivery": ("ProductSalesOrg", "ProductDistributionChnl", "ProductSalesStatus",
                               "IsMarkedForDeletion"),
    "A_ProductSalesTax": ("Country", "TaxCategory", "TaxClassification"),
    "A_ProductUnitsOfMeasure": ("AlternativeUnit", "to_InternationalArticleNumber",),
    "A_ProductUnitsOfMeasureEAN": ("ProductStandardID", "IsMainGlobalTradeItemNumber"),
}  # fmt: skip


class ProductSource(SapSource):
    """SAP's products, read through the iFlow's read entry point from `API_PRODUCT_SRV`."""

    what = "the products"

    def entity_set(self, ctx: Context) -> EntitySet:
        """`A_Product`, keyed by `Product`, its related records expanded."""
        return PRODUCTS

    def reads(self, ctx: Context) -> str:
        """The language of the products' names."""
        return side_settings(ctx).language

    def record(self, ctx: Context, row: Row) -> Record:
        """SAP's product as a record, its name in the connection's language."""
        return {
            "Product": row.get("Product"),
            "ProductType": row.get("ProductType"),
            "BaseUnit": row.get("BaseUnit"),
            "ProductGroup": row.get("ProductGroup"),
            CHANGE_TIME: time_or_none(row.get(CHANGE_TIME), CHANGE_TIME),
            "ProductDescription": _name(row, side_settings(ctx).language),
            "Barcodes": _barcodes(row),
            "SalesAreas": _in_order(
                [
                    {
                        "SalesOrganization": area.get("ProductSalesOrg"),
                        "DistributionChannel": area.get("ProductDistributionChnl"),
                        "ProductSalesStatus": area.get("ProductSalesStatus"),
                        "IsMarkedForDeletion": area.get("IsMarkedForDeletion"),
                    }
                    for area in related(row, "to_SalesDelivery")
                ]
            ),
            "SalesTaxes": _in_order(
                [
                    {
                        "Country": tax.get("Country"),
                        "TaxCategory": tax.get("TaxCategory"),
                        "TaxClassification": tax.get("TaxClassification"),
                    }
                    for tax in related(row, "to_ProductSalesTax")
                ]
            ),
        }

    def fetch(self, ctx: Context, keys: Sequence[str]) -> Iterator[Block]:
        """The products of these numbers, one call each; a number SAP no longer has as `Deleted`."""
        client = ODataClient(ctx, f"fetching {self.what}")
        with self.logged(ctx, client):
            records: list[Record] = []
            deletes: list[Deleted] = []
            for key in keys:
                found = client.rows(PATH, {"$filter": f"Product eq {literal(key)}", "$expand": EXPAND})
                records += [self.record(ctx, row) for row in found]
                if not found:
                    deletes.append(Deleted(key))
            yield Block(records, deletes=deletes, last=True)


def _name(row: Row, language: str) -> object:
    """The product's name in `language`, or None."""
    names = [
        each.get("ProductDescription") for each in related(row, "to_Description") if each.get("Language") == language
    ]
    return names[0] if names else None


def _barcodes(row: Row) -> list[dict[str, object]]:
    """Every barcode (EAN) of the product, each with its unit: SAP may mark one as main for each unit (the owner, 22-Dec-2026)."""
    return _in_order(
        [
            {
                "AlternativeUnit": unit.get("AlternativeUnit"),
                "ProductStandardID": barcode.get("ProductStandardID"),
                "IsMainGlobalTradeItemNumber": barcode.get("IsMainGlobalTradeItemNumber"),
            }
            for unit in related(row, "to_ProductUnitsOfMeasure")
            for barcode in related(unit, "to_InternationalArticleNumber")
        ]
    )


def _in_order(records: list[dict[str, object]]) -> list[dict[str, object]]:
    """The records sorted by their values: SAP promises no order, and another one is no change of the product."""
    return sorted(records, key=lambda record: [str(value) for value in record.values()])
