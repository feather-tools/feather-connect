"""The dashboard's Sync by ID pages: a dataset's sync form, a sync sent from it, and a sync's answers (issue 208).

The form (GET `/data/<dataset>/sync`) is for a caller with the right to sync records, on a dataset
fed by events whose source fetches by key; anyone else gets the not-allowed page (audited), or
not found. Its POST calls `fcon_server.syncing.sync_records` with the ids typed and answers 303
to the sync's answers page; the same form sent again goes to the same page, nothing new stored
(sync-by-id, design decision 5). A refused sync is the form again with the alert and what was
typed: 400, or 409 for a sync id of another dataset.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from starlette.exceptions import HTTPException

from fcon_server import sync_views as views
from fcon_server.data_pages import DATASET_PATH
from fcon_server.data_views import sync_answers_path
from fcon_server.pages import render
from fcon_server.run_pages import caller_of, id_in, id_or_none, only_plain_names, store_of, who_of, with_reason
from fcon_server.run_views import sentence
from fcon_server.setting_forms import shown
from fcon_server.store.ids import new_id
from fcon_server.syncing import SyncAsked, SyncRefusedError, answers, ids_from_text, sync_records
from fcon_server.syncing.form import sync_form

SYNC_PATH = DATASET_PATH + "/sync"
ANSWERS_PATH = DATASET_PATH + "/syncs/{sync_id}"
NO_ROUTE = SyncRefusedError("routes", "tick at least one route to force push to", "Tick the routes to send to.")


def _form_page(
    request: Request, name: str, typed: views.Typed, alert: str | None = None, status: int = 200
) -> Response:
    """The dataset's sync form holding `typed`, with a refusal's text if any."""
    form = sync_form(store_of(request), caller_of(request), name)
    view = views.sync_form_view(who_of(request), form, typed, alert, recent_syncs(request, name))
    return render("sync.html", view, status, request=request)


def recent_syncs(request: Request, name: str) -> tuple[views.RecentSyncLine, ...]:
    """The dataset's latest syncs, newest first, for "Recent syncs"."""
    found = answers.recent_syncs(store_of(request), caller_of(request), name)
    return tuple(views.recent_sync_line(name, each) for each in found)


def _sent(request: Request, name: str, typed: views.Typed) -> Response:
    """Starts the sync typed; answers 303 to its answers page, or the form again with the refusal."""
    caller = caller_of(request)
    if typed.reason.strip():
        caller = with_reason(caller, typed.reason)
    asked = SyncAsked(name, ids_from_text(typed.ids), typed.force, typed.routes or (), typed.request)
    try:
        if typed.force and not typed.routes:
            raise NO_ROUTE
        started = sync_records(store_of(request), caller, asked)
    except SyncRefusedError as refusal:
        status = 409 if refusal.check == "request" else 400
        return _form_page(request, name, typed, sentence(refusal.problem), status)
    return RedirectResponse(sync_answers_path(name, started.id), status_code=303)


def _answers_page(request: Request, name: str, sync_id: UUID) -> Response:
    """The sync's answers page; 404 for a sync that is not the dataset's."""
    try:
        sync = answers.sync_answers(store_of(request), caller_of(request), name, sync_id)
    except LookupError:
        raise HTTPException(404) from None
    return render("sync_answers.html", views.sync_answers_view(who_of(request), name, sync), request=request)


def router() -> APIRouter:
    """The routes of the Sync by ID pages."""
    routes = APIRouter(dependencies=[Depends(only_plain_names)])

    @routes.get(SYNC_PATH)
    def form_page(request: Request, name: str) -> Response:
        """The dataset's sync form, with a new sync id."""
        return shown(lambda: _form_page(request, name, views.Typed(new_id())))

    @routes.post(SYNC_PATH)
    def sync_form_sent(  # noqa: PLR0913  # the address's name and the form's five fields
        request: Request,
        name: str,
        sync_request: Annotated[str, Form(alias="request")],
        ids: Annotated[str, Form()] = "",
        force: Annotated[str, Form()] = "",
        route: Annotated[list[str] | None, Form()] = None,
        reason: Annotated[str, Form()] = "",
    ) -> Response:
        """Starts the sync the form asks for, once for its sync id."""
        sync_id = id_or_none(sync_request)
        if sync_id is None:
            raise HTTPException(400)
        typed = views.Typed(sync_id, ids, force == "on", tuple(route or ()), reason)
        return shown(lambda: _sent(request, name, typed))

    @routes.get(ANSWERS_PATH)
    def answers_page(request: Request, name: str, sync_id: str) -> Response:
        """A sync's answers."""
        return shown(lambda: _answers_page(request, name, id_in(sync_id)))

    return routes
