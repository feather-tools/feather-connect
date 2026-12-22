"""The stream "prices": SAP's selling prices of one condition type, one record per product, sales area and start day.

Read from `API_SLSPRICINGCONDITIONRECORD_SRV`'s `A_SlsPrcgCndnRecdValidity`, the condition type
the connection sets (PPR0 unless set), its condition record expanded for the amount and currency
(else the validity's own), and kept in SAP's names (design decision 2). Its key, `PriceKey`, is
`<Material>|<SalesOrganization>|<DistributionChannel>|<ConditionType>|<start day>`: the business
key, not the condition record's number, which SAP changes when a price is made again. The option
`sales_area` ("1000/10") reads one sales area alone, so a flow can give each store its own slice
(design decision 9). A price is fetched by its key, one filtered read each; a key of the wrong
shape, or not of this stream's condition type and sales area, is `Deleted` without a call
(design decision 6).
"""

import re
from collections.abc import Iterator, Sequence
from datetime import date
from typing import cast

from fcon_connector_sap_s4_cpi.odata import ODataClient, Row
from fcon_connector_sap_s4_cpi.paging import CHANGE_TIME, EntitySet
from fcon_connector_sap_s4_cpi.reading import SapSource, side_settings
from fcon_connector_sap_s4_cpi.values import day_of, decimal_of, literal, time_of
from fcon_sdk.changes import Block, Record
from fcon_sdk.connectors import Context
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.values import Deleted

PATH = "sap/opu/odata/sap/API_SLSPRICINGCONDITIONRECORD_SRV/A_SlsPrcgCndnRecdValidity"
CONDITION_RECORD = "to_SlsPrcgConditionRecord"  # the validity's condition record, with its amount and currency
KEY_PARTS = ("Material", "SalesOrganization", "DistributionChannel", "ConditionType")  # then the start day
START = "ConditionValidityStartDate"
_SALES_AREA = re.compile(r"([^/]+)/([^/]+)")


class PriceSource(SapSource):
    """SAP's selling prices, read through the iFlow's read entry point; `sales_area` ("1000/10") reads one alone."""

    what = "the prices"

    def __init__(self, *, sales_area: str | None = None) -> None:
        if sales_area is not None and not _SALES_AREA.fullmatch(sales_area):
            raise FlowCodeError(
                "bad-sales-area",
                "the stream prices",
                f"a sales area is a sales organisation and a distribution channel, and {sales_area!r} is not",
                'Give them with a slash, such as sales_area="1000/10", or leave it out for every sales area.',
            )
        self.sales_area = sales_area

    def entity_set(self, ctx: Context) -> EntitySet:
        """The validities of the connection's condition type, in the stream's sales area when it has one."""
        clauses = [f"ConditionType eq {literal(side_settings(ctx).condition_type)}"]
        if self.sales_area is not None:
            organisation, channel = self.sales_area.split("/")
            clauses += [f"SalesOrganization eq {literal(organisation)}", f"DistributionChannel eq {literal(channel)}"]
        return EntitySet(PATH, "ConditionRecord", expand=CONDITION_RECORD, filters=tuple(clauses))

    def record(self, ctx: Context, row: Row) -> Record:
        """SAP's validity as a price record, its amount and currency from its condition record when SAP gave it."""
        start = day_of(row.get(START), START)
        given = row.get(CONDITION_RECORD)
        condition: Row = {**row, **cast(Row, given)} if isinstance(given, dict) else row
        return {
            "PriceKey": "|".join([*(str(row.get(part)) for part in KEY_PARTS), start.isoformat()]),
            **{part: row.get(part) for part in KEY_PARTS},
            START: start,
            "ConditionValidityEndDate": day_of(row.get("ConditionValidityEndDate"), "ConditionValidityEndDate"),
            "ConditionRateValue": decimal_of(condition.get("ConditionRateValue"), "ConditionRateValue"),
            "ConditionCurrency": condition.get("ConditionCurrency"),
            "ConditionRecord": row.get("ConditionRecord"),
            CHANGE_TIME: time_of(row.get(CHANGE_TIME), CHANGE_TIME),
        }

    def fetch(self, ctx: Context, keys: Sequence[str]) -> Iterator[Block]:
        """The prices of these keys, one filtered read each; a key SAP has no price of, or not this stream's, `Deleted`."""
        client = ODataClient(ctx, f"fetching {self.what}")
        with self.logged(ctx, client):
            records: list[Record] = []
            deletes: list[Deleted] = []
            for key in keys:
                found = self._found(ctx, client, key)
                records += [self.record(ctx, row) for row in found]
                if not found:
                    deletes.append(Deleted(key))
            yield Block(records, deletes=deletes, last=True)

    def _found(self, ctx: Context, client: ODataClient, key: str) -> list[Row]:
        """SAP's validities of one key; none, without a call, for a key not of this stream's prices."""
        clauses = self._key_clauses(ctx, key)
        if clauses is None:
            return []
        return client.rows(PATH, {"$filter": " and ".join(clauses), "$expand": CONDITION_RECORD})

    def _key_clauses(self, ctx: Context, key: str) -> list[str] | None:
        """The `$filter` clauses of a key's five parts; None for one of the wrong shape or not this stream's."""
        *parts, start = key.split("|")
        try:
            day = date.fromisoformat(start)
        except ValueError:
            return None
        if len(parts) != len(KEY_PARTS) or parts[3] != side_settings(ctx).condition_type:
            return None
        if self.sales_area is not None and "/".join(parts[1:3]) != self.sales_area:
            return None
        clauses = [f"{field} eq {literal(value)}" for field, value in zip(KEY_PARTS, parts, strict=True)]
        return [*clauses, f"{START} eq datetime'{day.isoformat()}T00:00:00'"]
