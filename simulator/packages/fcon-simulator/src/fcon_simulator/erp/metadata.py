"""The ERP's `$metadata` of its products and prices services, as a program reads it through an iFlow (issue 124).

A small EDMX document per service naming its entity sets, enough for a connector's self-check to
see the service answer; it describes no properties. iflows.py passes `GET <service>/$metadata` of
the services in METADATA_SERVICES alone, after the sign-in, as the ERP's answer.
"""

import re

from fastapi.responses import Response

from fcon_simulator.erp.odata import PRICE_SET, PRODUCT_SET, SERVICES

METADATA = re.compile(rf"{re.escape(SERVICES)}(?P<service>[A-Za-z0-9_]+)/\$metadata")  # a service's $metadata path
METADATA_SERVICES = {  # the services whose $metadata passes, and the entity sets each names
    PRODUCT_SET.service: (
        PRODUCT_SET.name,
        "A_ProductDescription",
        "A_ProductSalesDelivery",
        "A_ProductSalesTax",
        "A_ProductUnitsOfMeasure",
        "A_ProductUnitsOfMeasureEAN",
    ),
    PRICE_SET.service: (PRICE_SET.name, "A_SlsPrcgConditionRecord"),
}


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
    entity_sets = "".join(
        f'<EntitySet Name="{name}" EntityType="{service}.{name}Type"/>' for name in METADATA_SERVICES[service]
    )
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<edmx:Edmx Version="1.0" xmlns:edmx="http://schemas.microsoft.com/ado/2007/06/edmx">'
        '<edmx:DataServices xmlns:m="http://schemas.microsoft.com/ado/2007/08/dataservices/metadata"'
        ' m:DataServiceVersion="2.0">'
        f'<Schema Namespace="{service}" xmlns="http://schemas.microsoft.com/ado/2008/09/edm">'
        f'<EntityContainer Name="{service}_Entities" m:IsDefaultEntityContainer="true">'
        f"{entity_sets}</EntityContainer></Schema></edmx:DataServices></edmx:Edmx>"
    )


def metadata_answer(service: str) -> Response:
    """The ERP's answer to a read of `service`'s `$metadata`: its EDMX document."""
    return Response(edmx(service), media_type="application/xml")
