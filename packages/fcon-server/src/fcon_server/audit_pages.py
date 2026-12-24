"""The audit log's pages: the records, newest first and narrowed as the address says, and one record (dashboard-pages).

The routes read through `fcon_server.users.audit_log`, which refuses anyone but an administrator
and audits the refusal. Nothing here changes anything.
"""

from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import Response
from starlette.exceptions import HTTPException

from fcon_server import audit_views as views
from fcon_server.administration_forms import asked_text, page_of
from fcon_server.pages import render
from fcon_server.run_pages import caller_of, store_of, who_of
from fcon_server.run_views import AUDIT_PATH, BEFORE_FIELD
from fcon_server.users.audit_log import ACTIONS, KINDS, PEOPLE, AuditFilter, audit_page, audit_record


def _id_or_none(text: str) -> UUID | None:
    """The id written as `text`, or None for one that is not an id."""
    try:
        return UUID(text)
    except ValueError:
        return None


def _narrowed(request: Request) -> AuditFilter:
    """What the address narrows the log to; an unknown choice narrows nothing."""
    query = request.query_params
    by, action, kind = query.get(views.BY_FIELD), query.get(views.ACTION_FIELD), query.get(views.KIND_FIELD)
    return AuditFilter(
        by if by in views.WHO else PEOPLE,
        asked_text(request, views.NAME_FIELD).strip(),
        action if action in ACTIONS else None,
        kind if kind in KINDS else None,
        asked_text(request, views.ITEM_FIELD).strip(),
    )


def router() -> APIRouter:
    """The routes of the audit log's pages."""
    routes = APIRouter()

    @routes.get(AUDIT_PATH)
    def audit_log_page(request: Request) -> Response:
        """The records as the address narrows and pages them."""

        def found() -> Response:
            """The page the address asks for."""
            narrowed, before = _narrowed(request), _id_or_none(request.query_params.get(BEFORE_FIELD, ""))
            records = audit_page(store_of(request), caller_of(request), narrowed, before)
            return render("audit.html", views.audit_view(who_of(request), records, narrowed, before), request=request)

        return page_of(found)

    @routes.get(AUDIT_PATH + "/{record}")
    def audit_record_page(request: Request, record: str) -> Response:
        """One record, field by field."""
        record_id = _id_or_none(record)
        if record_id is None:
            raise HTTPException(404)

        def found() -> Response:
            """The record's page."""
            kept = audit_record(store_of(request), caller_of(request), record_id)
            return render("audit_record.html", views.record_view(who_of(request), kept), request=request)

        return page_of(found)

    return routes
