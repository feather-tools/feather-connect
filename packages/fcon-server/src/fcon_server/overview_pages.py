"""The pages under Overview: the flow picture, the record counts, readiness, the budgets and the search (dashboard-pages).

Every one only shows, for anyone who may see the overview; each reads through its service
(`fcon_server.dashboard`, `fcon_server.events.periods`), builds its view (`overview_views`) and
renders its template. What a page is narrowed to is in its address, so the address can be shared.
A flow named in it that the code does not declare shows as such, and an address field that is not
one of its values stands for the first.
"""

from fastapi import APIRouter, Request
from fastapi.responses import Response

from fcon_server import overview_views as views
from fcon_server.dashboard.budgets import budgets_shown
from fcon_server.dashboard.counts import counts, period_of
from fcon_server.dashboard.paging import parse_key
from fcon_server.dashboard.picture import picture
from fcon_server.dashboard.search import search
from fcon_server.events.periods import periods_page
from fcon_server.pages import render
from fcon_server.run_pages import caller_of, clock_of, store_of, who_of
from fcon_server.run_views import (
    BEFORE_FIELD,
    BUDGETS_PATH,
    COUNTS_PATH,
    FLOW_FIELD,
    PICTURE_PATH,
    READINESS_PATH,
    SEARCH_PATH,
)


def _asked(request: Request, name: str) -> str:
    """A field of the address, empty when it has none; without NUL, which no name holds and Postgres refuses."""
    return request.query_params.get(name, "").replace("\0", "")


def router() -> APIRouter:
    """The routes of the pages under Overview."""
    routes = APIRouter()

    @routes.get(PICTURE_PATH)
    def picture_page(request: Request) -> Response:
        """How the data goes, from source to destination, of every flow or of the one chosen."""
        flow = _asked(request, FLOW_FIELD) or None
        shown = picture(store_of(request), caller_of(request), clock_of(request).now(), flow)
        return render("flow_picture.html", views.picture_view(who_of(request), shown, flow), request=request)

    @routes.get(COUNTS_PATH)
    def counts_page(request: Request) -> Response:
        """The records received and sent in a period, by flow, dataset and route."""
        flow = _asked(request, FLOW_FIELD) or None
        period = period_of(
            _asked(request, views.PERIOD_FIELD), _asked(request, views.DAY_FIELD), clock_of(request).now()
        )
        counted = counts(store_of(request), caller_of(request), period, flow)
        return render("record_counts.html", views.counts_view(who_of(request), counted, flow), request=request)

    @routes.get(READINESS_PATH)
    def readiness_page(request: Request) -> Response:
        """The periods of the flows that wait for their data, and what each still waits for."""
        flow, before = _asked(request, FLOW_FIELD) or None, _asked(request, BEFORE_FIELD)
        found = periods_page(store_of(request), caller_of(request), flow, parse_key(before))
        return render("readiness.html", views.readiness_view(who_of(request), found, flow, before), request=request)

    @routes.get(BUDGETS_PATH)
    def budgets_page(request: Request) -> Response:
        """Each call budget's limits and use, who uses it, and the work waiting for it."""
        shown = budgets_shown(store_of(request), caller_of(request))
        return render("budgets.html", views.budgets_view(who_of(request), shown), request=request)

    @routes.get(SEARCH_PATH)
    def search_page(request: Request) -> Response:
        """The names that hold the words typed, and the records of exactly that key."""
        typed = _asked(request, views.SEARCH_FIELD)
        found = search(store_of(request), caller_of(request), typed)
        return render("search.html", views.search_view(who_of(request), typed, found), request=request)

    return routes
