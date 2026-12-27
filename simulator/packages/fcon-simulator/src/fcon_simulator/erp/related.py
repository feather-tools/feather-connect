"""A product's and a price's related records, as the ERP serves them with `$expand` (issue 124, design decision 10).

ERP 1 keeps flat entries (kinds.py, so the control page edits them as any kind); a read that
expands a navigation gets SAP's related records built from them: a product's description in
English, its sales areas with their sales status, its tax classification for India, and its unit
of measure with its barcode; a price's condition record; a condition record's validity. odata.py calls these builders as it
writes an entity; they hold no state and read nothing but the entry they are given. Each record's
link writes its key as every link of ERP 1 does (links.py).
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import NamedTuple

from fcon_simulator.erp.dates import odata_date
from fcon_simulator.erp.links import link_literal
from fcon_simulator.kit import Entry

PRODUCT_SERVICE = "API_PRODUCT_SRV"
PRICE_SERVICE = "API_SLSPRICINGCONDITIONRECORD_SRV"
LANGUAGE = "EN"  # the one language ERP 1 holds descriptions in
TAX_COUNTRY, TAX_CATEGORY = "IN", "JOIG"  # where a product's tax classification applies, and for which tax
BARCODE_CATEGORY = "HE"  # the ERP's category of an EAN-13 barcode
UNITS = "to_ProductUnitsOfMeasure"
BARCODES = f"{UNITS}/to_InternationalArticleNumber"  # a unit of measure's barcodes, named under it
VALIDITIES = "to_SlsPrcgCndnRecdValidity"  # a condition record's validities
# What every condition record says alike: its amount is per one piece, and it is not deleted.
CONDITION_RECORD_FIXED = {"ConditionQuantity": "1", "ConditionQuantityUnit": "PC", "ConditionIsDeleted": False}

type Builder = Callable[[Entry, str, frozenset[str]], dict[str, object]]


class SalesArea(NamedTuple):
    """One sales area a product is sold in: its sales organisation, distribution channel and sales status ("" for none)."""

    organization: str
    channel: str
    status: str


@dataclass(frozen=True)
class Related:
    """The related records an entity set builds from its flat entries: the paths `$expand` may name, and the builder.

    `build(entry, base, expand)` gives the navigations `expand` names, each under its name, for
    the entity at the iFlow address `base`.
    """

    paths: frozenset[str]
    build: Builder


def sales_areas(text: str) -> list[SalesArea]:
    """The sales areas a product's flat field holds, `1000/10, 2000/10:02`: a sales status after the colon.

    Read leniently, as a person typed it on the control page: spaces and empty parts are ignored,
    and a part without a slash is a sales organisation with no channel.
    """
    areas: list[SalesArea] = []
    for part in (part.strip() for part in text.split(",")):
        if not part:
            continue
        area, _colon, status = part.partition(":")
        organization, _slash, channel = area.strip().partition("/")
        areas.append(SalesArea(organization.strip(), channel.strip(), status.strip()))
    return areas


def _quoted(value: object) -> str:
    """A value as a link writes it in a key: quoted, a quote in it doubled, percent-encoded inside the quotes."""
    return link_literal(str(value))


def _metadata(base: str, service: str, entity_set: str, key_text: str) -> dict[str, str]:
    """A related record's `__metadata`: its address under the iFlow at `base`, by its key as written, and its type."""
    return {"uri": f"{base}sap/opu/odata/sap/{service}/{entity_set}({key_text})", "type": f"{service}.{entity_set}Type"}


def _record(base: str, entity_set: str, key: Mapping[str, object], fields: Mapping[str, object]) -> dict[str, object]:
    """A product's related record of `entity_set`: `__metadata`, its key's fields, then its other fields."""
    key_text = ",".join(f"{name}={_quoted(value)}" for name, value in key.items())
    return {"__metadata": _metadata(base, PRODUCT_SERVICE, entity_set, key_text), **key, **fields}


def _description(product: Entry, base: str) -> dict[str, object]:
    """The product's description in English."""
    key = {"Product": product.get("Product", ""), "Language": LANGUAGE}
    return _record(base, "A_ProductDescription", key, {"ProductDescription": product.get("ProductDescription", "")})


def _sales_deliveries(product: Entry, base: str) -> list[dict[str, object]]:
    """One record per sales area the product is sold in, with its sales status there."""
    return [
        _record(
            base,
            "A_ProductSalesDelivery",
            {"Product": product.get("Product", ""), "ProductSalesOrg": area.organization,
             "ProductDistributionChnl": area.channel},
            {"ProductSalesStatus": area.status, "IsMarkedForDeletion": False},
        )
        for area in sales_areas(str(product.get("SalesAreas", "")))
    ]  # fmt: skip


def _sales_tax(product: Entry, base: str) -> dict[str, object]:
    """The product's tax classification for India's tax category."""
    key = {"Product": product.get("Product", ""), "Country": TAX_COUNTRY, "TaxCategory": TAX_CATEGORY}
    return _record(base, "A_ProductSalesTax", key, {"TaxClassification": product.get("TaxClassification", "")})


def _unit_of_measure(product: Entry, base: str, with_barcodes: bool) -> dict[str, object]:
    """The product's base unit as its one unit of measure; with `with_barcodes`, its barcode under it (none without one)."""
    barcode = str(product.get("GlobalTradeItemNumber", ""))
    key = {"Product": product.get("Product", ""), "AlternativeUnit": product.get("BaseUnit", "")}
    unit = _record(
        base,
        "A_ProductUnitsOfMeasure",
        key,
        {"QuantityNumerator": "1", "QuantityDenominator": "1", "GlobalTradeItemNumber": barcode},
    )
    if with_barcodes:
        found = [] if not barcode else [_barcode(key, barcode, base)]
        unit["to_InternationalArticleNumber"] = {"results": found}
    return unit


def _barcode(unit_key: Mapping[str, object], barcode: str, base: str) -> dict[str, object]:
    """A unit of measure's one barcode, marked as its main one."""
    key = {**unit_key, "ConsecutiveNumber": "1"}
    fields = {"ProductStandardID": barcode, "InternationalArticleNumberCat": BARCODE_CATEGORY,
              "IsMainGlobalTradeItemNumber": True}  # fmt: skip
    return _record(base, "A_ProductUnitsOfMeasureEAN", key, fields)


def product_related(product: Entry, base: str, expand: frozenset[str]) -> dict[str, object]:
    """The related records of `product` that `expand` names, each under its navigation (PRODUCT_RELATED's paths)."""
    built: dict[str, object] = {}
    if "to_Description" in expand:
        built["to_Description"] = {"results": [_description(product, base)]}
    if "to_SalesDelivery" in expand:
        built["to_SalesDelivery"] = {"results": _sales_deliveries(product, base)}
    if "to_ProductSalesTax" in expand:
        built["to_ProductSalesTax"] = {"results": [_sales_tax(product, base)]}
    if expand & {UNITS, BARCODES}:
        built[UNITS] = {"results": [_unit_of_measure(product, base, BARCODES in expand)]}
    return built


def price_related(price: Entry, base: str, expand: frozenset[str]) -> dict[str, object]:
    """A price's condition record, its rate, currency and quantity, when `expand` names it: one record, not a list."""
    if "to_SlsPrcgConditionRecord" not in expand:
        return {}
    record = price.get("ConditionRecord", "")
    fields = {name: price.get(name, "") for name in ("ConditionType", "ConditionRateValue", "ConditionCurrency")}
    metadata = _metadata(base, PRICE_SERVICE, "A_SlsPrcgConditionRecord", _quoted(record))
    return {
        "to_SlsPrcgConditionRecord": {
            "__metadata": metadata,
            "ConditionRecord": record,
            **fields,
            **CONDITION_RECORD_FIXED,
        }
    }


def condition_record_related(price: Entry, base: str, expand: frozenset[str]) -> dict[str, object]:
    """A condition record's one validity, when `expand` names it: the price's product, sales area and days it has."""
    if VALIDITIES not in expand:
        return {}
    record, ends = price.get("ConditionRecord", ""), str(price.get("ConditionValidityEndDate", ""))
    key_text = f"ConditionRecord={_quoted(record)},ConditionValidityEndDate=datetime'{ends}T00:00:00'"
    validity = {
        "__metadata": _metadata(base, PRICE_SERVICE, "A_SlsPrcgCndnRecdValidity", key_text),
        "ConditionRecord": record,
        **{
            name: price.get(name, "")
            for name in ("Material", "SalesOrganization", "DistributionChannel", "ConditionType", "Customer")
        },
        **{name: odata_date(str(price[name])) for name in VALIDITY_DAYS if name in price},
    }
    return {VALIDITIES: {"results": [validity]}}


VALIDITY_DAYS = ("ConditionValidityStartDate", "ConditionValidityEndDate")
PRODUCT_RELATED = Related(
    frozenset({"to_Description", "to_SalesDelivery", "to_ProductSalesTax", UNITS, BARCODES}), product_related
)
PRICE_RELATED = Related(frozenset({"to_SlsPrcgConditionRecord"}), price_related)
CONDITION_RECORD_RELATED = Related(frozenset({VALIDITIES}), condition_record_related)
