"""The stream "products": SAP's products with their name, barcode, sales areas and tax (design decision 2).

Read from `API_PRODUCT_SRV`'s `A_Product`, its related records expanded, and kept in SAP's
names: `Product`, `ProductType`, `BaseUnit`, `ProductGroup`, `LastChangeDateTime`,
`ProductDescription` (in the connection's language, else None; `LastChangeDateTime` None too when
SAP gives none, for a product not changed since it was made), `GlobalTradeItemNumber` (the
barcode marked main, else the first, else None), `SalesAreas` (each with its sales status) and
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
    "A_Product": ("Product", "ProductType", "BaseUnit", "ProductGroup", "LastChangeDateTime", "to_Description",
                  "to_SalesDelivery", "to_ProductSalesTax", "to_ProductUnitsOfMeasure"),
    "A_ProductDescription": ("Language", "ProductDescription"),
    "A_ProductSalesDelivery": ("ProductSalesOrg", "ProductDistributionChnl", "ProductSalesStatus",
                               "IsMarkedForDeletion"),
    "A_ProductSalesTax": ("Country", "TaxCategory", "TaxClassification"),
    "A_ProductUnitsOfMeasure": ("to_InternationalArticleNumber",),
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
            "GlobalTradeItemNumber": _barcode(row),
            "SalesAreas": [
                {
                    "SalesOrganization": area.get("ProductSalesOrg"),
                    "DistributionChannel": area.get("ProductDistributionChnl"),
                    "ProductSalesStatus": area.get("ProductSalesStatus"),
                    "IsMarkedForDeletion": area.get("IsMarkedForDeletion"),
                }
                for area in related(row, "to_SalesDelivery")
            ],
            "SalesTaxes": [
                {
                    "Country": tax.get("Country"),
                    "TaxCategory": tax.get("TaxCategory"),
                    "TaxClassification": tax.get("TaxClassification"),
                }
                for tax in related(row, "to_ProductSalesTax")
            ],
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


def _barcode(row: Row) -> object:
    """The product's barcode (EAN) marked main, else its first, else None."""
    barcodes = [
        barcode
        for unit in related(row, "to_ProductUnitsOfMeasure")
        for barcode in related(unit, "to_InternationalArticleNumber")
    ]
    main = [each for each in barcodes if each.get("IsMainGlobalTradeItemNumber") is True]
    return (main or barcodes or [{}])[0].get("ProductStandardID")
