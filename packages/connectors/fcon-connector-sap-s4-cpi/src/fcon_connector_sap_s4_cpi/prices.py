"""The stream "prices": SAP's selling prices of one condition type, one record per product, sales area and start day."""

from fcon_sdk.connectors import Source


class PriceSource(Source):
    """SAP's selling prices, read through the iFlow's read entry point; `sales_area` ("1000/10") reads one alone."""

    def __init__(self, *, sales_area: str | None = None) -> None:
        self.sales_area = sales_area
