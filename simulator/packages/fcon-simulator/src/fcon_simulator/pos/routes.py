"""POS 1's own API, the calls a connector makes, under `/systems/pos-1/` (design decisions 1, 2, 4 to 7).

`POST /oauth/v2/token` trades the refresh token for an access token; every call under `/api/v1/`
carries that token, names the organization, and is answered in the POS's format (answers.py): the
invoices read, one invoice read alone with its line items (lines.py), an item created or changed.
"""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from fcon_simulator.kit import SystemState
from fcon_simulator.pos.answers import PosRefusal, day_limit, no_such_organization, success
from fcon_simulator.pos.invoices import invoices_page, invoices_query, one_invoice
from fcon_simulator.pos.items import change_item, create_item, item_body
from fcon_simulator.pos.lines import lines_of, listen
from fcon_simulator.pos.scenarios import DAY_LIMIT_REACHED
from fcon_simulator.pos.tokens import SignIn

ORGANIZATION = "60001"  # the one organization POS 1 has


def routes(state: SystemState) -> APIRouter:
    """POS 1's routes, on its state: the token address, the invoices and the items; its invoices' lines kept."""
    router = APIRouter()
    sign_in = SignIn(state)
    listen(state)

    @router.post("/oauth/v2/token")
    async def token(request: Request) -> JSONResponse:
        """An access token for the refresh token the form carries."""
        return sign_in.trade(await request.form())

    _invoice_routes(router, state, sign_in)
    _item_routes(router, state, sign_in)
    return router


def admit(state: SystemState, sign_in: SignIn, request: Request, organization_id: str | None) -> None:
    """Refuse a call under `/api/v1/` without a current access token, naming another organization, or past the daily limit."""
    sign_in.check(request.headers.get("Authorization"))
    if organization_id != ORGANIZATION:
        raise no_such_organization()
    if state.hits(DAY_LIMIT_REACHED.name):
        raise day_limit(state.clock())


def _invoice_routes(router: APIRouter, state: SystemState, sign_in: SignIn) -> None:
    """The read of the invoices, changed since a time and a page at a time, and of one invoice alone."""

    @router.get("/api/v1/invoices")
    async def read_invoices(
        request: Request,
        organization_id: str | None = None,
        last_modified_time: str | None = None,
        page: str | None = None,
        per_page: str | None = None,
    ) -> JSONResponse:
        """The page of invoices changed since a time that the query asks for."""
        try:
            admit(state, sign_in, request, organization_id)
            query = invoices_query(last_modified_time, page, per_page)
        except PosRefusal as refusal:
            return refusal.answer()
        return JSONResponse(success("success", **invoices_page(state, query)))

    @router.get("/api/v1/invoices/{invoice_id}")
    async def read_invoice(request: Request, invoice_id: str, organization_id: str | None = None) -> JSONResponse:
        """One invoice, with its line items."""
        try:
            admit(state, sign_in, request, organization_id)
            invoice = one_invoice(state, invoice_id)
        except PosRefusal as refusal:
            return refusal.answer()
        return JSONResponse(success("success", invoice={**invoice, "line_items": lines_of(state, invoice_id)}))


def _item_routes(router: APIRouter, state: SystemState, sign_in: SignIn) -> None:
    """The item calls: one item created or changed a call."""

    @router.post("/api/v1/items")
    async def add_item(request: Request, organization_id: str | None = None) -> JSONResponse:
        """Create an item: kept as an item POS 1 was sent."""
        try:
            admit(state, sign_in, request, organization_id)
            item = create_item(state, await item_body(request, state))
        except PosRefusal as refusal:
            return refusal.answer()
        return JSONResponse(success("The item has been added.", item=item), status_code=201)

    @router.put("/api/v1/items/{item_id}")
    async def update_item(request: Request, item_id: str, organization_id: str | None = None) -> JSONResponse:
        """Change an item: kept as an item POS 1 was sent, and a change of its rate as a price."""
        try:
            admit(state, sign_in, request, organization_id)
            item = change_item(state, item_id, await item_body(request, state))
        except PosRefusal as refusal:
            return refusal.answer()
        return JSONResponse(success("Item information has been updated.", item=item))
