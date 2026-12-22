"""The stream "prices": SAP's selling prices of one condition type, one record per product, sales area and start day.

Read from `API_SLSPRICINGCONDITIONRECORD_SRV`'s condition records (`A_SlsPrcgConditionRecord`) of
the condition type the connection sets (PPR0 unless set), each with its validities expanded: one
price per validity, its amount and currency from the condition record, kept in SAP's names (design
decision 2), with the quantity it is for and SAP's deletion flag (design decision 3c). SAP shows a
change time on the condition record, but documents its day count for asking what changed, so a
read from a position asks, in two queries, the condition records SAP's day count (`NumberOfDaysSinceLastChange`) says changed since the day
of the position less the look-back, and those created since the day before it; both page by the
condition record, and the read's last block is at the time it began (design decisions 3b, 3c). A first read
and a list ask every condition record of the type. Its key, `PriceKey`, is
`<Material>|<SalesOrganization>|<DistributionChannel>|<ConditionType>|<start day>`, then
`|<Field>=<value>` for each field a special price is for (`SpecialFor`, a customer's, a price
list's, a blocked price's; design decision 3d), `%` and `|` encoded: the business key, not the
condition record's number, which SAP changes when a price is made again. The option
`sales_area` ("1000/10") keeps one sales area's prices alone, after the read, since OData V2 can't
filter on a related record, so a flow can give each store its own slice (design decision 9). A
price is fetched by its key, one filtered read of the validities each; a key of the wrong shape,
or not of this stream's condition type and sales area, is `Deleted` without a call (design
decision 6).
"""

import re
from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import TypeGuard

from fcon_connector_sap_s4_cpi.odata import ODataClient, Row
from fcon_connector_sap_s4_cpi.paging import OVERLAP, EntitySet, by_key, held_blocks, placed, resumed
from fcon_connector_sap_s4_cpi.reading import SapSource, related, related_one, side_settings
from fcon_connector_sap_s4_cpi.values import day_of, decimal_of, literal
from fcon_sdk.changes import Block, Record
from fcon_sdk.connectors import Context
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.values import Deleted, Partition, Position

API = "API_SLSPRICINGCONDITIONRECORD_SRV"  # the service whose $metadata names READS
SERVICE = f"sap/opu/odata/sap/{API}"
CONDITION_RECORDS = f"{SERVICE}/A_SlsPrcgConditionRecord"  # what a read and a list ask
VALIDITIES = f"{SERVICE}/A_SlsPrcgCndnRecdValidity"  # what a fetch asks, by a price's five fields
CONDITION_RECORD = "to_SlsPrcgConditionRecord"  # a validity's condition record, with its amount and currency
VALIDITIES_OF_RECORD = "to_SlsPrcgCndnRecdValidity"  # a condition record's validities
DAYS_SINCE_CHANGE = "NumberOfDaysSinceLastChange"  # SAP's day count: 0 for today, -1 for never changed
KEY_PARTS = ("Material", "SalesOrganization", "DistributionChannel", "ConditionType")  # then the start day
START = "ConditionValidityStartDate"
TIME_ZONE_DAY = timedelta(days=1)  # SAP counts days in its own time zone, at most a day off UTC's
_SALES_AREA = re.compile(r"([^/]+)/([^/]+)")
_NUMBERS = frozenset(  # the fields SAP keeps as numbers, with every document's item: `0` when empty
    {
        "ConfigurationNumber",
        "CrsCtlgMappgPriceVersionNumber",
        "Personnel",
        "SubscriptionContractDuration",
        "WBSElementInternalID",
    }
)
_EMPTY_NUMBER = re.compile(r"0{3,}")
_ENCODED = re.compile(r"%25|%7C")  # a key's encoded percent and bar
# What a validity holds that is not what makes a price special: its key's own parts, what describes
# the record (number, application, processing status, scale base, ETag), and what a price takes
# from its condition record, which a simulated validity may carry flat (design decision 3d).
NOT_SPECIAL = frozenset(
    {
        *KEY_PARTS, START, "ConditionValidityEndDate", "ConditionRecord", "ConditionApplication",
        "ConditionProcessingStatus", "ConditionScaleBasisValue", "ETag", "__metadata",
        "ConditionRateValue", "ConditionCurrency", "ConditionQuantity", "ConditionQuantityUnit",
        "ConditionIsDeleted", "CreationDate", "LastChangeDateTime",
    }
)  # fmt: skip
READS = {  # every entity set the stream reads, its properties and navigations, which the self-check looks for
    "A_SlsPrcgConditionRecord": ("ConditionRecord", "ConditionType", "ConditionRateValue", "ConditionCurrency",
                                 "ConditionQuantity", "ConditionQuantityUnit", "ConditionIsDeleted", "CreationDate",
                                 DAYS_SINCE_CHANGE, VALIDITIES_OF_RECORD),
    "A_SlsPrcgCndnRecdValidity": ("ConditionRecord", *KEY_PARTS, START, "ConditionValidityEndDate", CONDITION_RECORD),
}  # fmt: skip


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
        """The condition records of the connection's condition type, their validities expanded."""
        clause = f"ConditionType eq {literal(side_settings(ctx).condition_type)}"
        return EntitySet(CONDITION_RECORDS, "ConditionRecord", expand=VALIDITIES_OF_RECORD, filters=(clause,))

    def reads(self, ctx: Context) -> str:
        """The connection's condition type, then the sales area read alone: `PPR0`, `PPR0 1000/10`."""
        condition_type = side_settings(ctx).condition_type
        return condition_type if self.sales_area is None else f"{condition_type} {self.sales_area}"

    def read(self, ctx: Context, pos: Position | None, partition: Partition | None = None) -> Iterator[Block]:
        """The blocks of the prices SAP changed or made since the day of `pos` less ten minutes; every price the first time.

        Every block is where the read started but the last, which is at the time the read began
        (design decision 3c). Every price is read, too, when `pos` is of another condition type or
        sales area. `partition` is not used: a slice of the prices is
        its own source (design decision 9).
        """
        now, of = ctx.clock(), self.reads(ctx)
        since = resumed(pos, of)
        ended = placed(now.isoformat(), of)
        client = ODataClient(ctx, f"reading {self.what}")
        with self.logged(ctx, client):
            every = self.entity_set(ctx)
            queries = [every] if since is None else _changed_or_made(every, since, now)
            pages = (self.rows(ctx, page) for query in queries for page in by_key(client, query))
            yield from held_blocks(pages, lambda row: self.record(ctx, row), pos, after=lambda: ended)

    def rows(self, ctx: Context, page: list[Row]) -> list[Row]:
        """Each validity of the page's condition records, with its condition record; only the stream's sales area's."""
        return [
            {**validity, CONDITION_RECORD: condition}
            for condition in page
            for validity in related(condition, VALIDITIES_OF_RECORD)
            if self.sales_area in (None, f"{validity.get('SalesOrganization')}/{validity.get('DistributionChannel')}")
        ]

    def record(self, ctx: Context, row: Row) -> Record:
        """SAP's validity as a price record, its amount, quantity and deletion flag from its condition record.

        The amount is per the quantity (349.00 per 100 PC); the flag is kept as SAP gives it (design decision 3c).
        """
        start = day_of(row.get(START), START)
        condition = related_one(row, CONDITION_RECORD)
        special = special_for(row)
        return {
            "PriceKey": price_key([*(row.get(part) for part in KEY_PARTS), start.isoformat()], special),
            **{part: row.get(part) for part in KEY_PARTS},
            START: start,
            "ConditionValidityEndDate": day_of(row.get("ConditionValidityEndDate"), "ConditionValidityEndDate"),
            "ConditionRateValue": _decimal(condition.get("ConditionRateValue"), "ConditionRateValue"),
            "ConditionCurrency": condition.get("ConditionCurrency"),
            "ConditionQuantity": _decimal(condition.get("ConditionQuantity"), "ConditionQuantity"),
            "ConditionQuantityUnit": condition.get("ConditionQuantityUnit"),
            "ConditionIsDeleted": condition.get("ConditionIsDeleted"),
            "ConditionRecord": row.get("ConditionRecord"),
            "SpecialFor": special,
        }

    def fetch(self, ctx: Context, keys: Sequence[str]) -> Iterator[Block]:
        """The prices of these keys, one filtered read each; a key SAP has no price of, or not this stream's, `Deleted`."""
        client = ODataClient(ctx, f"fetching {self.what}")
        with self.logged(ctx, client):
            records: list[Record] = []
            deletes: list[Deleted] = []
            for key in keys:
                found = self._found(ctx, client, key)
                records += found
                if not found:
                    deletes.append(Deleted(key))
            yield Block(records, deletes=deletes, last=True)

    def _found(self, ctx: Context, client: ODataClient, key: str) -> list[Record]:
        """The price of one key: SAP's validities of its five parts, kept when their own key is it.

        None, without a call, for a key not of this stream's prices.
        """
        clauses = self._key_clauses(ctx, key)
        if clauses is None:
            return []
        validities = EntitySet(VALIDITIES, "ConditionRecord", expand=CONDITION_RECORD, filters=tuple(clauses))
        rows = (row for page in by_key(client, validities) for row in page)
        return [record for record in (self.record(ctx, row) for row in rows) if record["PriceKey"] == key]

    def _key_clauses(self, ctx: Context, key: str) -> list[str] | None:
        """The `$filter` clauses of a key's five first parts; None for one of the wrong shape or not this stream's."""
        *parts, start = [_decoded(part) for part in key.split("|")[: len(KEY_PARTS) + 1]]
        specials = key.split("|")[len(KEY_PARTS) + 1 :]
        try:
            day = date.fromisoformat(start)
        except ValueError:
            return None
        if len(parts) != len(KEY_PARTS) or parts[3] != side_settings(ctx).condition_type:
            return None
        if any("=" not in each for each in specials):
            return None
        if self.sales_area is not None and "/".join(parts[1:3]) != self.sales_area:
            return None
        # An empty part is not asked: SAP may keep it empty or null, and the row's own key settles it.
        clauses = [f"{field} eq {literal(value)}" for field, value in zip(KEY_PARTS, parts, strict=True) if value]
        return [*clauses, f"{START} eq datetime'{day.isoformat()}T00:00:00'"]


def special_for(validity: Row) -> dict[str, str]:
    """What a price is special for: the validity's other filled key fields, by SAP's names, sorted; {} for a general one.

    Filled is a text neither empty nor SAP's empty number, three zeros or more, or `0` in a
    field SAP keeps as a number: elsewhere `0` and `00` are codes, such as the tax classification of an exempt customer, or a division. SAP's names start with a capital: its navigations (`to_...`) and anything else do not. A blocked price
    (`ConditionReleaseStatus`) counts: it is not the general one (design decision 3d).
    """
    return {
        name: value.strip()
        for name, value in sorted(validity.items())
        if name[:1].isupper() and name not in NOT_SPECIAL and not name.startswith("BPFor") and _filled(value, name)
    }


def _filled(value: object, name: str) -> TypeGuard[str]:
    """Whether a validity's field is filled: a text neither empty nor SAP's empty number (`000000`; `0` in a number's field)."""
    if not isinstance(value, str) or not value.strip():
        return False
    is_number = name in _NUMBERS or name.endswith("Item")
    return not (_EMPTY_NUMBER.fullmatch(value.strip()) or (is_number and not value.strip().strip("0")))


def price_key(parts: list[object], special: dict[str, str]) -> str:
    """A price's key: its five parts, then `<Field>=<value>` for each it is special for, `|` between, each encoded."""
    spelled = [_encoded("" if part is None else str(part)) for part in parts]
    return "|".join([*spelled, *(f"{_encoded(name)}={_encoded(value)}" for name, value in special.items())])


def _encoded(text: str) -> str:
    """A key's part with `%` written `%25` and `|` `%7C`, so a key splits one way only."""
    return text.replace("%", "%25").replace("|", "%7C")


def _decoded(text: str) -> str:
    """A key's part as it was before `_encoded`."""
    return _ENCODED.sub(lambda found: "%" if found.group() == "%25" else "|", text)


def _changed_or_made(every: EntitySet, pos: str, now: datetime) -> list[EntitySet]:
    """The two queries of a read from `pos`: the condition records changed, then those made, since its day less the look-back.

    SAP's day count is asked up to the whole days since then, plus one; the creation day from the
    day before: SAP counts days in its own time zone, and a record read twice is dropped by the hub.
    """
    since = (datetime.fromisoformat(pos) - OVERLAP).astimezone(UTC).date()
    days = (now.astimezone(UTC).date() - since).days + TIME_ZONE_DAY.days
    changed = (f"{DAYS_SINCE_CHANGE} ge 0", f"{DAYS_SINCE_CHANGE} le {days}")
    made = (f"CreationDate ge datetime'{(since - TIME_ZONE_DAY).isoformat()}T00:00:00'",)
    return [replace(every, filters=(*every.filters, *changed)), replace(every, filters=(*every.filters, *made))]


def _decimal(value: object, field: str) -> object:
    """A price's amount, or the quantity it is for, as a decimal; None when SAP gives none."""
    return None if value is None else decimal_of(value, field)
