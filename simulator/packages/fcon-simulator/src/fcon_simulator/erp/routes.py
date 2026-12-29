"""ERP 1's own API, the calls a connector makes, under `/systems/erp-1/` (light-simulator, design decision 2).

`POST /oauth/token` gives a bearer token for client credentials (tokens.py); every call under
`/api/` needs it. The materials and the prices are read a page at a time, changed since a time, or
one alone by material number; a sale is posted by its bill number (sales.py). Every refusal is
answered `{"error": ...}` (json_api.py).
"""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from fcon_simulator.erp.sales import take_sale
from fcon_simulator.json_api import changed_records, error_answer, list_query, page_of, time_text
from fcon_simulator.kit import Refusal, SystemState, json_object
from fcon_simulator.tokens import TokenDesk, add_token_route, token_desk

SERVED = ("materials", "prices")  # the kinds read through the same calls, each keyed by material number


def routes(state: SystemState) -> APIRouter:
    """ERP 1's routes, on its state: the token address, the reads of each served kind, and the sales."""
    router = APIRouter()
    desk = token_desk(state)
    add_token_route(router, desk)
    for kind in SERVED:
        _read_routes(router, state, desk, kind)

    @router.put("/api/sales/{bill}")
    async def post_sale(request: Request, bill: str) -> JSONResponse:
        """Keep the sale of `bill`, in place of one posted before under it."""
        try:
            desk.admit(request.headers.get("Authorization"))
            sale = take_sale(state, bill, await json_object(request))
        except Refusal as refusal:
            return error_answer(refusal)
        return JSONResponse({"sale": sale})

    return router


def _read_routes(router: APIRouter, state: SystemState, desk: TokenDesk, kind: str) -> None:
    """The reads of `kind`: the list, a page at a time and changed since a time, and one alone."""

    @router.get(f"/api/{kind}")
    async def read_list(request: Request) -> JSONResponse:
        """The page of the kind's entries changed since a time that the query asks for."""
        try:
            desk.admit(request.headers.get("Authorization"))
            query = list_query(request.query_params)
            records, has_more = page_of(changed_records(state, kind, query.changed_since), query)
        except Refusal as refusal:
            return error_answer(refusal)
        return JSONResponse({kind: records, "has_more": has_more})

    @router.get(f"/api/{kind}/{{material}}")
    async def read_one(request: Request, material: str) -> JSONResponse:
        """One entry of the kind, by its material number."""
        try:
            desk.admit(request.headers.get("Authorization"))
            with state.lock:
                entry = state.served_one(kind, material)
                changed_at = state.changed_at(kind, material)
        except Refusal as refusal:
            return error_answer(refusal)
        return JSONResponse({**entry, "changed_at": time_text(changed_at)})
