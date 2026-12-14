"""The dashboard's run pages: the overview, the runs, a run, a task and a run's log (basic-dashboard).

Each route reads through `fcon_server.dashboard` in the signed-in user's tenant, builds its view
(`fcon_server.run_views`) and renders its template. An id that is not one, or a run or task the
tenant has not, answers the not-found page (design decision 7). Every route sits behind the gate.
`store_of`, `caller_of` and `who_of` are what every dashboard route reads from its request; the
Connections pages (`fcon_server.connection_pages`) read them too.
"""

from typing import cast
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from starlette.exceptions import HTTPException

from fcon_server import run_views as views
from fcon_server.dashboard import logs, overview, runs, tasks
from fcon_server.dashboard.paging import parse_key
from fcon_server.pages import render
from fcon_server.store.clock import Clock
from fcon_server.store.errors import NotFoundError
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller
from fcon_server.users.sessions import SignedIn


def _signed_in(request: Request) -> SignedIn:
    """The signed-in user, which the gate put on the request."""
    return cast(SignedIn, request.state.signed_in)


def caller_of(request: Request) -> Caller:
    """The signed-in user as a caller of the services."""
    return _signed_in(request).caller


def store_of(request: Request) -> Store:
    """The app's store."""
    return cast(Store, request.app.state.store)


def _clock(request: Request) -> Clock:
    """The app's clock."""
    return cast(Clock, request.app.state.clock)


def who_of(request: Request) -> views.Who:
    """Who is signed in, and where, as the header shows it."""
    signed_in = _signed_in(request)
    environment = cast(str, request.app.state.site.environment)
    return views.Who(environment, signed_in.display_name or signed_in.name, signed_in.role)


def _id(text: str) -> UUID:
    """The id in an address; one that is not an id answers not found."""
    try:
        return UUID(text)
    except ValueError:
        raise HTTPException(404) from None


def _query(request: Request, name: str) -> str:
    """A field of the address's query, or "" when it is not there."""
    return request.query_params.get(name, "")


def _one_of(text: str, allowed: tuple[str, ...] | list[str]) -> str | None:
    """`text` when it is one of `allowed`, else None: an unknown choice narrows nothing."""
    return text if text in allowed else None


def router() -> APIRouter:
    """The routes of the run pages."""
    routes = APIRouter()

    @routes.get(views.OVERVIEW_PATH)
    def overview_page(request: Request) -> HTMLResponse:
        """The overview: failed runs, workers, waiting work."""
        shown = overview.overview(store_of(request), caller_of(request), _clock(request).now())
        return render("overview.html", views.overview_view(who_of(request), shown), request=request)

    @routes.get(views.RUNS_PATH)
    def runs_page(request: Request) -> HTMLResponse:
        """The runs, newest first, narrowed and paged as the address asks."""
        store, caller = store_of(request), caller_of(request)
        flows = runs.flow_names(store, caller)
        narrowed = runs.RunsFilter(
            _one_of(_query(request, views.FLOW_FIELD), flows), _one_of(_query(request, views.STATE_FIELD), runs.STATES)
        )
        before = parse_key(_query(request, views.BEFORE_FIELD))
        page = runs.runs_page(store, caller, narrowed, before)
        view = views.runs_view(
            who_of(request),
            page,
            _clock(request).now(),
            flows=flows,
            narrowed=narrowed,
            before="" if before is None else before.text(),
        )
        return render("runs.html", view, request=request)

    @routes.get(views.RUNS_PATH + "/{run_id}")
    def run_page(request: Request, run_id: str) -> HTMLResponse:
        """A run and its tasks."""
        run = _id(run_id)
        try:
            detail = runs.run_detail(store_of(request), caller_of(request), run)
        except NotFoundError:
            raise HTTPException(404) from None
        return render("run.html", views.run_view(who_of(request), detail, _clock(request).now()), request=request)

    @routes.get(views.RUNS_PATH + "/{run_id}/tasks/{task_id}")
    def task_page(request: Request, run_id: str, task_id: str) -> HTMLResponse:
        """A task: its attempts, a page of its record keys and a page of its log."""
        run, task = _id(run_id), _id(task_id)
        store, caller = store_of(request), caller_of(request)
        asked = views.TaskPages(_query(request, views.KEYS_FIELD), _query(request, views.AFTER_FIELD))
        try:
            detail = tasks.task_detail(store, caller, run, task)
            keys = tasks.record_keys(store, caller, run, task, tasks.parse_position(asked.keys))
            log = logs.task_log(store, caller, run, task, parse_key(asked.after))
        except NotFoundError:
            raise HTTPException(404) from None
        return render("task.html", views.task_view(who_of(request), detail, keys, log, asked), request=request)

    @routes.get(views.RUNS_PATH + "/{run_id}/log")
    def log_page(request: Request, run_id: str) -> HTMLResponse:
        """A run's whole log, narrowed to warnings and errors when asked, and paged."""
        run = _id(run_id)
        problems_only = _query(request, views.PROBLEMS_FIELD) == "1"
        after = parse_key(_query(request, views.AFTER_FIELD))
        try:
            log = logs.run_log(store_of(request), caller_of(request), run, after, problems_only=problems_only)
        except NotFoundError:
            raise HTTPException(404) from None
        view = views.log_view(
            who_of(request), log, problems_only=problems_only, after="" if after is None else after.text()
        )
        return render("run_log.html", view, request=request)

    return routes
