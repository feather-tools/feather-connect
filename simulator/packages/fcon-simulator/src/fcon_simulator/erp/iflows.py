"""ERP 1's own API: the integration layer's sign-in and its read and write iFlows (design decisions 1, 2, 5 and 6).

Under the system's address: `POST /oauth/token` signs a program in (sign_in.py), and
`/http/fcon/read/<ERP path>` and `/http/fcon/write/<ERP path>` pass calls on to the ERP's product,
price, sales order and material document APIs (odata.py). The integration layer checks a call against its iFlow's
allow-list before anything else: a path or method it does not pass, or every call while
`allow-list-refused` is on, is refused 403 in the integration layer's plain text. Then the sign-in, then
the iFlow's own description (`_info`, info.py), or the ERP's own answer: a read (with the sign-in's
security token when a GET asks for it, and a document's items or a product's related records with
`$expand`), a service's `$metadata` (metadata.py), a change of a product or a price (writes.py), or
a document posted (postings.py, decision 10). Each answer says who gave it in `X-Fcon-Source`: `cpi`
for the integration layer, `sap` for the ERP (issue 124).
"""

import re
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal
from urllib.parse import parse_qs

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse

from fcon_simulator.erp.filters import passes, sort_key
from fcon_simulator.erp.info import INFO, OLD_IFLOW, iflow_info
from fcon_simulator.erp.metadata import metadata_answer, metadata_service
from fcon_simulator.erp.odata import (
    CHANGE_TIME,
    ENTITY_SETS,
    PRODUCT_SET,
    EntitySet,
    Held,
    ODataError,
    entity,
    entity_query,
    held_at,
    items_by_document,
    items_of,
    key_in_path,
    list_query,
    served_as_held,
)
from fcon_simulator.erp.postings import post
from fcon_simulator.erp.sign_in import (
    TOKEN_LIFETIME_S,
    SignIn,
    SignIns,
    bearer_token,
    has_client_credentials,
)
from fcon_simulator.erp.writes import CSRF_FETCH_FAILED, CSRF_HEADER, Writer, wants_security_token, write
from fcon_simulator.kit import Entry, Scenario, SystemState

ALLOW_LIST_REFUSED = Scenario(  # applied below
    "allow-list-refused", "iFlow allow-list refused", description="403 from the integration layer, every call"
)
LAYER_REFUSAL = (
    "Forbidden: the integration flow does not allow this call."  # the integration layer's answer names no data
)
IFLOW_METHODS = {"read": frozenset({"GET"}), "write": frozenset({"GET", "PATCH", "POST"})}  # what each iFlow passes
ANY_METHOD = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]  # all reach the allow-list
TARGET = re.compile(r"(?P<path>[^()]+)(?:\((?P<key>.*)\))?")  # an entity set, and a key in parentheses
SIGN_INS: weakref.WeakKeyDictionary[SystemState, SignIns] = weakref.WeakKeyDictionary()  # each state's, made once
NOT_SIGNED_IN = ODataError(401, "Sign in first: send a bearer token from /oauth/token.", {"WWW-Authenticate": "Bearer"})
ERP_REFUSES_PRODUCTS = Scenario(  # applied below
    "erp-refuses-products", "ERP refusing the products", description="403 from the ERP on every read of the products"
)
PRODUCTS_REFUSAL = "No authorization for API_PRODUCT_SRV"  # the ERP's words for a user without the products' role
ANSWERED_BY = "X-Fcon-Source"  # the answer's header naming who gave it
type Answerer = Literal["cpi", "sap"]  # the integration layer, or the ERP behind it
LAYER: Answerer = "cpi"
ERP: Answerer = "sap"


@dataclass(frozen=True)
class Target:
    """What an iFlow call is for: an entity set, and the key literal of one entity (None: the list)."""

    entity_set: EntitySet
    key_literal: str | None


@dataclass(frozen=True)
class IflowInfo:
    """A call for the iFlow's own description (`_info`), which the integration layer answers."""


@dataclass(frozen=True)
class ServiceMetadata:
    """A call for one of the ERP's services' `$metadata`."""

    service: str


type Call = Target | IflowInfo | ServiceMetadata


def answered_by(answerer: Answerer, answer: Response) -> Response:
    """`answer`, marked as given by `answerer` (`X-Fcon-Source`)."""
    answer.headers[ANSWERED_BY] = answerer
    return answer


def routes(state: SystemState) -> APIRouter:
    """ERP 1's own API on `state`, with the state's sign-ins: every app built on it shares them."""
    sign_ins = sign_ins_of(state)
    router = APIRouter()

    @router.post("/oauth/token")
    async def sign_in(request: Request) -> Response:
        """Sign a program in with client credentials: the integration layer's answer."""
        return answered_by(LAYER, await sign_in_answer(sign_ins, request))

    @router.api_route("/http/fcon/{iflow}/{erp_path:path}", methods=ANY_METHOD)
    async def through_an_iflow(request: Request, iflow: str, erp_path: str) -> Response:
        """A call through the read or the write iFlow: the allow-list, the sign-in, then the iFlow's or the ERP's answer."""
        call = allowed_call(iflow, request.method, erp_path)
        if call is None or state.hits(ALLOW_LIST_REFUSED.name):
            return answered_by(LAYER, PlainTextResponse(LAYER_REFUSAL, status_code=403))
        signed_in = sign_ins.signed_in(bearer_token(request.headers.get("authorization", "")))
        if signed_in is None:
            return answered_by(LAYER, NOT_SIGNED_IN.answer())
        if isinstance(call, IflowInfo):
            return answered_by(LAYER, JSONResponse(iflow_info(iflow, old=state.hits(OLD_IFLOW.name))))
        try:
            answer = await erp_answer(state, Writer(sign_ins, signed_in), call, request, iflow_address(request, iflow))
        except ODataError as refusal:
            answer = refusal.answer()
        return answered_by(ERP, answer)

    return router


async def sign_in_answer(sign_ins: SignIns, request: Request) -> JSONResponse:
    """A new sign-in's bearer token, for client credentials (any id and secret, in basic auth); else why not."""
    if not has_client_credentials(request.headers.get("authorization", "")):
        return JSONResponse({"error": "invalid_client"}, status_code=401)
    form = parse_qs((await request.body()).decode("utf-8", errors="replace"))
    if form.get("grant_type") != ["client_credentials"]:
        return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)
    return JSONResponse({"access_token": sign_ins.sign_in(), "token_type": "bearer", "expires_in": TOKEN_LIFETIME_S})


async def erp_answer(
    state: SystemState, writer: Writer, call: Target | ServiceMetadata, request: Request, base: str
) -> Response:
    """The ERP's answer to a call the iFlow passed: a service's `$metadata`, a document posted, a change, or a read."""
    if isinstance(call, ServiceMetadata):
        return with_security_token(state, writer.signed_in, request, lambda: metadata_answer(call.service))
    if request.method == "POST":
        return await post(state, writer, call.entity_set, request, base)
    if request.method == "PATCH":
        key = key_in_path(call.entity_set, call.key_literal or "")[call.entity_set.kind.key]
        return await write(state, writer, call.entity_set.kind, key, request)
    return with_security_token(state, writer.signed_in, request, lambda: read(state, call, request, base))


def iflow_address(request: Request, iflow: str) -> str:
    """Where `iflow` answers, as a program reaches it: under the prefix the system is mounted at, if any."""
    root = str(request.scope.get("root_path", "")).rstrip("/")
    return str(request.base_url.replace(path=f"{root}/http/fcon/{iflow}/"))


def sign_ins_of(state: SystemState) -> SignIns:
    """The sign-ins kept for `state`: made, and forgotten at each of its resets, the first time it is asked."""
    sign_ins = SIGN_INS.get(state)
    if sign_ins is None:
        sign_ins = SIGN_INS[state] = SignIns(state)
        state.reset_listeners.append(sign_ins.forget_all)
    return sign_ins


def allowed_call(iflow: str, method: str, erp_path: str) -> Call | None:
    """What the call is for, when the iFlow passes it; else None.

    Its own description or a service's `$metadata`, each a GET through either iFlow, or an entity
    set (allowed_target).
    """
    is_a_get = method == "GET" and iflow in IFLOW_METHODS
    if erp_path == INFO:
        return IflowInfo() if is_a_get else None
    service = metadata_service(erp_path)
    if service is not None:
        return ServiceMetadata(service) if is_a_get else None
    return allowed_target(iflow, method, erp_path)


def allowed_target(iflow: str, method: str, erp_path: str) -> Target | None:
    """What the call is for, when the iFlow's allow-list passes its method and path; else None."""
    found = TARGET.fullmatch(erp_path)
    if method not in IFLOW_METHODS.get(iflow, ()) or found is None:
        return None
    entity_set = ENTITY_SETS.get(found.group("path"))
    if entity_set is None:
        return None
    one, document = found.group("key") is not None, entity_set.items is not None
    if (method == "PATCH" and (not one or document)) or (method == "POST" and (one or not document)):
        return None  # a change is of one product or price; a post makes a document, in its list
    return Target(entity_set, found.group("key"))


def with_security_token(
    state: SystemState, signed_in: SignIn, request: Request, read: Callable[[], Response]
) -> Response:
    """The ERP's answer to a GET, `read()`, with the sign-in's security token when it asks for it (Fetch)."""
    if not wants_security_token(request):
        return read()
    if state.hits(CSRF_FETCH_FAILED.name):
        raise ODataError(500, "The security token could not be fetched.")
    answer = read()
    answer.headers[CSRF_HEADER] = signed_in.security_token
    return answer


def read(state: SystemState, target: Target, request: Request, base: str) -> JSONResponse:
    """The ERP's answer to a read: the list, or one entity with its version in the `ETag` header.

    While `erp-refuses-products` is on, a read of the products is refused 403, as the ERP refuses a
    user without the products' role.
    """
    options = dict(request.query_params)
    entity_set = target.entity_set
    if entity_set is PRODUCT_SET and state.hits(ERP_REFUSES_PRODUCTS.name):
        raise ODataError(403, PRODUCTS_REFUSAL)
    if target.key_literal is None:
        return _read_list(state, entity_set, options, base)
    key = key_in_path(entity_set, target.key_literal)
    query = entity_query(options, entity_set)
    with state.lock:
        one = held_at(state, entity_set, key)
        items = _items(state, entity_set, query.expand)
        body = entity(entity_set, one, base, query, None if items is None else items_of(entity_set, one.entry, items))
    return JSONResponse({"d": body}, headers={"ETag": one.version})


def _items(
    state: SystemState, entity_set: EntitySet, expand: frozenset[str]
) -> dict[tuple[str, ...], list[Entry]] | None:
    """A document's items by document, when the read expands them; else None."""
    if entity_set.items is None or entity_set.items.navigation not in expand:
        return None
    return items_by_document(state, entity_set.items)


def _fields(one: Held) -> dict[str, object]:
    """An entity's fields as a filter and an order see them: as held, and its change time."""
    return {**one.entry, CHANGE_TIME: one.changed_at}


def _read_list(state: SystemState, entity_set: EntitySet, options: dict[str, str], base: str) -> JSONResponse:
    """The entities of `entity_set` the filter passes, in the order asked (else by key); every match unless $top says fewer."""
    query = list_query(options, entity_set)
    kind = entity_set.kind
    with state.lock:
        served = [served_as_held(state, kind, entry) for entry in state.served(kind.name)]
        chosen = [one for one in served if passes(query.where, _fields(one))]
        if query.order:
            in_order = sort_key(query.order, entity_set.compared)
            chosen.sort(key=lambda one: in_order(_fields(one)))
        items = _items(state, entity_set, query.expand)
        matches = [
            entity(entity_set, one, base, query, None if items is None else items_of(entity_set, one.entry, items))
            for one in chosen
        ]
    end = None if query.top is None else query.skip + query.top
    body: dict[str, object] = {"results": matches[query.skip : end]}
    if query.with_count:
        body["__count"] = str(len(matches))
    return JSONResponse({"d": body})
