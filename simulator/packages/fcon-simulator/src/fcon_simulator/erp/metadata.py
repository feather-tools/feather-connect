"""The ERP's `$metadata` of its products and prices services, as a program reads it through an iFlow (issue 124).

A small EDMX document per service naming its entity sets and, for each one's type, its properties
and navigations by name (no data types): enough for a connector's self-check to find every name
it reads. iflows.py passes `GET <service>/$metadata` of
the services in METADATA_SERVICES alone, after the sign-in, as the ERP's answer.
"""

import re

from fastapi.responses import Response

from fcon_simulator.erp.odata import CONDITION_RECORD_SET, PRICE_SET, PRODUCT_SET, SERVICES

METADATA = re.compile(rf"{re.escape(SERVICES)}(?P<service>[A-Za-z0-9_]+)/\$metadata")  # a service's $metadata path
ENTITY_TYPES = {  # each service's entity sets, and the properties and navigations (to_...) of each one's type
    PRODUCT_SET.service: {
        PRODUCT_SET.name: ("Product", "ProductType", "BaseUnit", "ProductGroup", "LastChangeDateTime", "CreationDate",
                           "ProductDescription", "to_Description", "to_SalesDelivery", "to_ProductSalesTax",
                           "to_ProductUnitsOfMeasure"),
        "A_ProductDescription": ("Product", "Language", "ProductDescription"),
        "A_ProductSalesDelivery": ("Product", "ProductSalesOrg", "ProductDistributionChnl", "ProductSalesStatus",
                                   "IsMarkedForDeletion"),
        "A_ProductSalesTax": ("Product", "Country", "TaxCategory", "TaxClassification"),
        "A_ProductUnitsOfMeasure": ("Product", "AlternativeUnit", "QuantityNumerator", "QuantityDenominator",
                                    "GlobalTradeItemNumber", "to_InternationalArticleNumber"),
        "A_ProductUnitsOfMeasureEAN": ("Product", "AlternativeUnit", "ConsecutiveNumber", "ProductStandardID",
                                       "InternationalArticleNumberCat", "IsMainGlobalTradeItemNumber"),
    },
    PRICE_SET.service: {
        PRICE_SET.name: ("ConditionRecord", "ConditionValidityEndDate", "Material", "SalesOrganization",
                         "DistributionChannel", "Customer", "ConditionType", "ConditionValidityStartDate", "ConditionRateValue",
                         "ConditionCurrency", "LastChangeDateTime", "to_SlsPrcgConditionRecord"),
        CONDITION_RECORD_SET.name: ("ConditionRecord", "ConditionType", "ConditionRateValue", "ConditionCurrency",
                                    "ConditionQuantity", "ConditionQuantityUnit", "ConditionIsDeleted",
                                    "CreationDate", "NumberOfDaysSinceLastChange", "to_SlsPrcgCndnRecdValidity"),
    },
}  # fmt: skip
METADATA_SERVICES = {service: tuple(types) for service, types in ENTITY_TYPES.items()}  # whose $metadata passes


def metadata_path(service: str) -> str:
    """The path of a service's `$metadata` under an iFlow."""
    return f"{SERVICES}{service}/$metadata"


def metadata_service(erp_path: str) -> str | None:
    """The service whose `$metadata` `erp_path` names, when it is one of METADATA_SERVICES; else None."""
    found = METADATA.fullmatch(erp_path)
    if found is None or found.group("service") not in METADATA_SERVICES:
        return None
    return found.group("service")


def edmx(service: str) -> str:
    """The EDMX document of `service`, one of METADATA_SERVICES: its entity container and entity sets.

    Every name in it is one of this module's own, so none needs escaping.
    """
    entity_types = "".join(
        f'<EntityType Name="{name}Type">{"".join(_member(member) for member in members)}</EntityType>'
        for name, members in ENTITY_TYPES[service].items()
    )
    entity_sets = "".join(
        f'<EntitySet Name="{name}" EntityType="{service}.{name}Type"/>' for name in METADATA_SERVICES[service]
    )
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<edmx:Edmx Version="1.0" xmlns:edmx="http://schemas.microsoft.com/ado/2007/06/edmx">'
        '<edmx:DataServices xmlns:m="http://schemas.microsoft.com/ado/2007/08/dataservices/metadata"'
        ' m:DataServiceVersion="2.0">'
        f'<Schema Namespace="{service}" xmlns="http://schemas.microsoft.com/ado/2008/09/edm">{entity_types}'
        f'<EntityContainer Name="{service}_Entities" m:IsDefaultEntityContainer="true">'
        f"{entity_sets}</EntityContainer></Schema></edmx:DataServices></edmx:Edmx>"
    )


def _member(name: str) -> str:
    """One member of an entity type: a navigation (to_...) or a property."""
    kind = "NavigationProperty" if name.startswith("to_") else "Property"
    return f'<{kind} Name="{name}"/>'


def metadata_answer(service: str) -> Response:
    """The ERP's answer to a read of `service`'s `$metadata`: its EDMX document."""
    return Response(edmx(service), media_type="application/xml")
