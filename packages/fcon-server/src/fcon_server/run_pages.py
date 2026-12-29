"""The dashboard's run pages: the overview, the runs, a run, a task and a run's log (basic-dashboard).

Each route reads through `fcon_server.dashboard` in the signed-in user's tenant, builds its view
(`fcon_server.run_views`) and renders its template. An id that is not one, or a run or task the
tenant has not, answers the not-found page (design decision 7). Every route sits behind the gate.
`store_of`, `caller_of`, `environment_of` and `who_of` are what every dashboard route reads from
its request; the other pages' modules (`connection_pages`, `package_pages`, …) read them too.

The run actions' forms (run-actions, design decision 2; `actions_router`) call
`fcon_server.dashboard.actions` and `fcon_server.api.runs.retry` with the reason typed. One that
works is answered with a redirect to the page of what it changed; a refused one with the page
itself and the refusal's text: 400 for a reason needed or a flow not in the code, 409 for a
version changed since read or a move the engine refuses, 403 for a role that may not.
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException

from fcon_server import run_views as views
from fcon_server.api import runs as api_runs
from fcon_server.api.environment import LONGEST_REASON, Environment, NeedsAReasonError, is_plain_text
from fcon_server.dashboard import actions, logs, overview, runs, tasks
from fcon_server.dashboard.attention import attention
from fcon_server.dashboard.counts import counts, period_of
from fcon_server.dashboard.paging import parse_key
from fcon_server.delivery.acting import NeedsWhyError
from fcon_server.delivery.ledger import StateMoveError as LedgerMoveError
from fcon_server.delivery.operating import OperationRefusedError
from fcon_server.engine.errors import StateMoveError
from fcon_server.overview_views import look_lines, records_today
from fcon_server.pages import not_allowed_page, render
from fcon_server.registry.retries import NotInstalledError
from fcon_server.store.clock import Clock
from fcon_server.store.errors import ChangedBySomeoneElseError, NotFoundError
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Action, Caller, NotAllowedError
from fcon_server.users.sessions import SignedIn
from fcon_server.worker.listing import hosts_unisolated

CHANGED_SINCE_READ = "Someone else changed the {} since it was read: here it is as it is now."


def _signed_in(request: Request) -> SignedIn:
    """The signed-in user, which the gate put on the request."""
    return cast(SignedIn, request.state.signed_in)


def caller_of(request: Request) -> Caller:
    """The signed-in user as a caller of the services."""
    return _signed_in(request).caller


def store_of(request: Request) -> Store:
    """The app's store."""
    return cast(Store, request.app.state.store)


def clock_of(request: Request) -> Clock:
    """The app's clock."""
    return cast(Clock, request.app.state.clock)


def now_of(request: Request) -> datetime:
    """The time now, by the app's clock."""
    return clock_of(request).now()


def environment_of(request: Request) -> Environment:
    """The environment the server runs as: its name, and whether every change needs a reason."""
    return cast(Environment, request.app.state.environment)


def who_of(request: Request) -> views.Who:
    """Who is signed in, and where, as the header shows it; and, for an operator or above, whether package hosts run unisolated."""
    signed_in = _signed_in(request)
    environment = environment_of(request)
    who = views.Who(
        environment.name,
        signed_in.display_name or signed_in.name,
        signed_in.role,
        environment.protected,
        may_decide_holds=signed_in.caller.may_decide_holds,
        may_see_personal_data=signed_in.caller.may_see_personal_data,
    )
    if who.may(Action.SEE_HOST_ISOLATION) and hosts_unisolated(store_of(request), caller_of(request)):
        return replace(who, unisolated=True)
    return who


def with_reason(caller: Caller, reason: str) -> Caller:
    """The caller with the reason typed in its context, for the change's audit record.

    A tab typed is a space. Answers 400 for a reason the API would refuse, which the form's own
    field can't send.
    """
    reason = reason.replace("\t", " ")
    if not is_plain_text(reason, LONGEST_REASON):
        raise HTTPException(400)
    return replace(caller, context=replace(caller.context, reason=reason))


def as_sentence(refused: Exception) -> str:
    """A refusal's own words, as a sentence."""
    return views.sentence(str(refused))


async def form_fields(request: Request) -> dict[str, str]:
    """Every field of a posted form by its name, for one whose fields' names are not fixed; 400 for a file or a NUL, which no field sends."""
    form = await request.form()
    fields = {name: value for name, value in form.items() if isinstance(value, str) and "\0" not in value}
    if len(fields) != len(form):
        raise HTTPException(400)
    return fields


def only_plain_names(request: Request) -> None:
    """A dependency of pages whose addresses name something: one with a NUL, which no name in the database has, is not found."""
    if any("\0" in str(each) for each in request.path_params.values()):
        raise HTTPException(404)


def plain(text: str) -> str:
    """A text an address gives, or "" for one no name can be: with NUL, which Postgres refuses, or another control character."""
    return text if is_plain_text(text, len(text)) else ""


def id_or_none(text: str) -> UUID | None:
    """The id written as `text`, or None for one that is not an id."""
    try:
        return UUID(text)
    except ValueError:
        return None


def id_in(text: str) -> UUID:
    """The id in an address; one that is not an id answers not found."""
    found = id_or_none(text)
    if found is None:
        raise HTTPException(404)
    return found


def _query(request: Request, name: str) -> str:
    """A field of the address's query, or "" when it is not there."""
    return request.query_params.get(name, "")


def _one_of(text: str, allowed: tuple[str, ...] | list[str]) -> str | None:
    """`text` when it is one of `allowed`, else None: an unknown choice narrows nothing."""
    return text if text in allowed else None


def _runs_page(request: Request, flow: str, alert: str | None = None, status_code: int = 200) -> HTMLResponse:
    """The runs narrowed to `flow` and the address's state, paged as it asks, with a refusal's text if any."""
    store, caller = store_of(request), caller_of(request)
    flows = runs.flow_names(store, caller)
    narrowed = runs.RunsFilter(_one_of(flow, flows), _one_of(_query(request, views.STATE_FIELD), runs.STATES))
    before = parse_key(_query(request, views.BEFORE_FIELD))
    page = runs.runs_page(store, caller, narrowed, before)
    view = views.runs_view(
        who_of(request),
        page,
        clock_of(request).now(),
        flows=flows,
        narrowed=narrowed,
        before="" if before is None else before.text(),
        alert=alert,
    )
    return render("runs.html", view, status_code, request=request)


def _run_page(request: Request, run: UUID, alert: str | None = None, status_code: int = 200) -> HTMLResponse:
    """A run and its tasks, with a refusal's text if any."""
    try:
        detail = runs.run_detail(store_of(request), caller_of(request), run)
    except NotFoundError:
        raise HTTPException(404) from None
    view = views.run_view(who_of(request), detail, clock_of(request).now(), alert)
    return render("run.html", view, status_code, request=request)


def _task_page(  # noqa: PLR0913  # the request, the run and task, how it was asked for, and a refusal
    request: Request,
    run: UUID,
    task: UUID,
    asked: views.TaskPages,
    alert: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    """A task: its attempts, a page of its record keys and a page of its log, with a refusal's text if any."""
    store, caller = store_of(request), caller_of(request)
    try:
        detail = tasks.task_detail(store, caller, run, task)
        keys = tasks.record_keys(store, caller, run, task, tasks.parse_position(asked.keys))
        log = logs.task_log(store, caller, run, task, parse_key(asked.after))
    except NotFoundError:
        raise HTTPException(404) from None
    view = views.task_view(who_of(request), detail, keys, log, asked, alert)
    return render("task.html", view, status_code, request=request)


def router() -> APIRouter:
    """The routes of the run pages."""
    routes = APIRouter()

    @routes.get(views.OVERVIEW_PATH)
    def overview_page(request: Request) -> HTMLResponse:
        """The overview: failed runs, workers, waiting work, today's records and what needs a look."""
        store, caller, now = store_of(request), caller_of(request), clock_of(request).now()
        shown = overview.overview(store, caller, now)
        today = counts(store, caller, period_of("today", "", now))
        found = attention(store, caller)
        who = who_of(request)
        view = views.overview_view(who, shown, records_today(today), look_lines(who, found))
        return render("overview.html", view, request=request)

    @routes.get(views.RUNS_PATH)
    def runs_page(request: Request) -> HTMLResponse:
        """The runs, newest first, narrowed and paged as the address asks."""
        return _runs_page(request, _query(request, views.FLOW_FIELD))

    @routes.get(views.RUNS_PATH + "/{run_id}")
    def run_page(request: Request, run_id: str) -> HTMLResponse:
        """A run and its tasks."""
        return _run_page(request, id_in(run_id))

    @routes.get(views.RUNS_PATH + "/{run_id}/tasks/{task_id}")
    def task_page(request: Request, run_id: str, task_id: str) -> HTMLResponse:
        """A task: its attempts, a page of its record keys and a page of its log."""
        asked = views.TaskPages(_query(request, views.KEYS_FIELD), _query(request, views.AFTER_FIELD))
        return _task_page(request, id_in(run_id), id_in(task_id), asked)

    @routes.get(views.RUNS_PATH + "/{run_id}/log")
    def log_page(request: Request, run_id: str) -> HTMLResponse:
        """A run's whole log, narrowed to warnings and errors when asked, and paged."""
        run = id_in(run_id)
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


type Refused = Callable[[str, int], Response]
"""A page answering a refusal: its text, and the status."""


def act(request: Request, reason: str, work: Callable[[Caller], str], refused: Refused, what: str) -> Response:
    """Runs one action as the caller, with the reason typed; answers a redirect to where `work` says, or a refusal.

    `refused(text, status)` is the page of the thing acted on, answering the refusal; `what` names
    that thing in the "changed since read" text.
    """
    try:
        where = work(with_reason(caller_of(request), reason))
    except NotAllowedError:
        return not_allowed_page()
    except NotFoundError:
        raise HTTPException(404) from None
    except ChangedBySomeoneElseError:
        return refused(CHANGED_SINCE_READ.format(what), 409)
    except (NeedsAReasonError, NeedsWhyError, actions.NoSuchFlowError) as refusal:
        return refused(as_sentence(refusal), 400)
    except (StateMoveError, LedgerMoveError, OperationRefusedError) as refusal:
        return refused(as_sentence(refusal), 409)
    except NotInstalledError as refusal:  # a retry of a task whose version was uninstalled
        return refused(f"{as_sentence(refusal)} {refusal.fix}", 409)
    return RedirectResponse(where, status_code=303)


def actions_router() -> APIRouter:
    """The routes of the run actions' forms: Run now, Cancel run and Retry."""
    routes = APIRouter()

    @routes.post(views.RUN_NOW_PATH)
    def run_now_form(request: Request, flow: Annotated[str, Form()], reason: Annotated[str, Form()] = "") -> Response:
        """Starts a run by hand of the flow: answers its run's page, or the flow's runs when it started one per row."""

        def work(caller: Caller) -> str:
            """Starts the runs and gives the page that shows them."""
            started = actions.run_now(store_of(request), caller, environment_of(request), flow)
            if len(started) == 1:
                return views.run_path(started[0])
            return views.address(views.RUNS_PATH, ((views.FLOW_FIELD, flow),))

        return act(request, reason, work, lambda text, status: _runs_page(request, flow, text, status), "flow")

    @routes.post(views.RUNS_PATH + "/{run_id}/cancel")
    def cancel_form(
        request: Request, run_id: str, version: Annotated[int, Form()], reason: Annotated[str, Form()] = ""
    ) -> Response:
        """Cancels the run at the version its page read, and answers its page."""
        run = id_in(run_id)

        def work(caller: Caller) -> str:
            """Cancels the run and gives its page."""
            actions.cancel(store_of(request), caller, environment_of(request), run, version)
            return views.run_path(run)

        return act(request, reason, work, lambda text, status: _run_page(request, run, text, status), "run")

    @routes.post(views.RUNS_PATH + "/{run_id}/tasks/{task_id}/retry")
    def retry_form(
        request: Request,
        run_id: str,
        task_id: str,
        version: Annotated[int, Form()],
        reason: Annotated[str, Form()] = "",
    ) -> Response:
        """Requeues the task at the version its page read, as `fcon retry` does, and answers its page."""
        run, task = id_in(run_id), id_in(task_id)

        def work(caller: Caller) -> str:
            """Retries the task, once it is found to be the run's, and gives its page."""
            tasks.task_detail(store_of(request), caller, run, task)
            api_runs.retry(store_of(request), caller, environment_of(request), task, version)
            return views.task_path(run, task)

        def refused(text: str, status: int) -> Response:
            """The task's page, answering the refusal."""
            return _task_page(request, run, task, views.TaskPages(), text, status)

        return act(request, reason, work, refused, "task")

    return routes
