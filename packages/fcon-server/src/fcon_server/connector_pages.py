"""The dashboard's Connectors pages: the connector packages in use, and a package's page (connector-packages, decision 8).

The routes call the catalog's service for the packages in use
(`fcon_server.catalog.connector_packages`), which reads only what recording stored and lets every
signed-in role see them (design decision 8: they hold no value an operator set), build the view
(`fcon_server.connector_views`) and render its template. They change nothing. A package no recorded code uses at that version, or another tenant's, is not
found (404), as any missing page.
"""

from fastapi import APIRouter, Request
from fastapi.responses import Response
from starlette.exceptions import HTTPException

from fcon_server import connector_views as views
from fcon_server.catalog.connector_packages import NoSuchConnectorPackageError, in_use, package_in_use
from fcon_server.pages import render
from fcon_server.run_pages import caller_of, store_of, who_of
from fcon_server.run_views import CONNECTORS_PATH

PACKAGE_PATH = CONNECTORS_PATH + "/{name}/{version:path}"


def router() -> APIRouter:
    """The routes of the Connectors pages."""
    routes = APIRouter()

    @routes.get(CONNECTORS_PATH)
    def list_page(request: Request) -> Response:
        """Every connector package the code uses now: its version, how many streams and operations, what uses it."""
        packages = in_use(store_of(request), caller_of(request))
        return render("connectors.html", views.list_view(who_of(request), packages), request=request)

    @routes.get(PACKAGE_PATH)
    def package_page(request: Request, name: str, version: str) -> Response:
        """What a package in use can do and what uses it, its streams and its operations."""
        try:
            package = package_in_use(store_of(request), caller_of(request), name, version)
        except NoSuchConnectorPackageError:
            raise HTTPException(404) from None
        return render("connector.html", views.package_view(who_of(request), package), request=request)

    return routes
