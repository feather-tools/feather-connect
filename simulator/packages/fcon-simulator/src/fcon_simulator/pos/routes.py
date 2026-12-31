"""POS 1's own API, the calls a connector makes, under `/systems/pos-1/` (light-simulator, design decisions 2 and 4).

`POST /oauth/token` trades POS 1's refresh token for a bearer token (tokens.py); every call under
`/api/` needs it. The bills are read with their lines, a page at a time and changed since a time,
or one alone (bills.py); an item or a price is sent by material number, a repeat replacing it.
Every refusal is answered `{"error": ...}` (json_api.py).
"""

from collections.abc import Mapping

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from fcon_simulator.json_api import error_answer, list_query, page_of
from fcon_simulator.kit import Entry, Refusal, SystemState, json_object
from fcon_simulator.pos.bills import bill_times, one_bill, served_bills
from fcon_simulator.tokens import TokenDesk, add_token_route, token_desk

# Made up, not secrets: the refresh tokens POS 1 takes, one for each side of a connection that reads and writes.
REFRESH_TOKENS = frozenset({"pos-1-refresh-token", "pos-1-refresh-token-2"})
RECEIVED = {"items": "item", "prices": "price"}  # each kind it is sent, and the name its answer gives one


def routes(state: SystemState) -> APIRouter:
    """POS 1's routes, on its state: the token address, the bills, and the items and prices it is sent."""
    router = APIRouter()
    desk = token_desk(state, REFRESH_TOKENS)
    bill_times(state)  # hears the lines' changes from the start
    add_token_route(router, desk)

    @router.get("/api/bills")
    async def read_bills(request: Request) -> JSONResponse:
        """The page of bills changed since a time that the query asks for, each with its lines."""
        try:
            desk.admit(request.headers.get("Authorization"))
            query = list_query(request.query_params)
            bills, has_more = page_of(served_bills(state, query.changed_since), query)
        except Refusal as refusal:
            return error_answer(refusal)
        return JSONResponse({"bills": bills, "has_more": has_more})

    @router.get("/api/bills/{bill}")
    async def read_bill(request: Request, bill: str) -> JSONResponse:
        """One bill, with its lines."""
        try:
            desk.admit(request.headers.get("Authorization"))
            record = one_bill(state, bill)
        except Refusal as refusal:
            return error_answer(refusal)
        return JSONResponse(record)

    for kind, one in RECEIVED.items():
        _received_route(router, state, desk, kind, one)
    return router


def _received_route(router: APIRouter, state: SystemState, desk: TokenDesk, kind: str, one: str) -> None:
    """`PUT /api/<kind>/{material}`: keep what a program sends of `kind`, in place of what it sent before."""

    @router.put(f"/api/{kind}/{{material}}")
    async def send(request: Request, material: str) -> JSONResponse:
        """Keep the entry the body gives, under the address's material number."""
        try:
            desk.admit(request.headers.get("Authorization"))
            entry = _receive(state, kind, material, await json_object(request))
        except Refusal as refusal:
            return error_answer(refusal)
        return JSONResponse({one: entry})


def _receive(state: SystemState, kind: str, material: str, body: Mapping[str, object]) -> Entry:
    """Keep `body` as an entry of `kind` under `material`; Refusal (422) when it names another material or cannot be kept."""
    if str(body.get("material", material)) != material:
        raise Refusal(f"The body's material, {body['material']!r}, is not the address's {material!r}.", "material")
    return state.receive(kind, {**body, "material": material})
