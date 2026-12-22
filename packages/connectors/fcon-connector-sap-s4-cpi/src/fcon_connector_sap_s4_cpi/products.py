"""The stream "products": SAP's products with their name, barcode, sales areas and tax (design decision 2)."""

from fcon_sdk.connectors import Source


class ProductSource(Source):
    """SAP's products, read through the iFlow's read entry point from `API_PRODUCT_SRV`."""
