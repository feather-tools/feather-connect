"""The dashboard's Workers page: the list of workers, as `fcon workers` gives it (packages-flows-workers-pages).

It reads `fcon_server.worker.listing`, for anyone signed in, builds its view
(`fcon_server.worker_views`) and renders its template. It changes nothing.
"""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from fcon_server.pages import render
from fcon_server.run_pages import caller_of, store_of, who_of
from fcon_server.run_views import WORKERS_PATH
from fcon_server.worker.listing import list_workers
from fcon_server.worker_views import workers_view


def router() -> APIRouter:
    """The route of the Workers page."""
    routes = APIRouter()

    @routes.get(WORKERS_PATH)
    def workers_page(request: Request) -> HTMLResponse:
        """The workers not stopped, what each hosts, the waiting work, and the versions no worker hosts."""
        listing = list_workers(store_of(request), caller_of(request))
        return render("workers.html", workers_view(who_of(request), listing), request=request)

    return routes
