"""ERP 1's own API: the integration layer's sign-in and its read and write iFlows (design decisions 1, 2, 5 and 6).

Under the system's address: `POST /oauth/token` signs a program in (sign_in.py), and
`/http/fcon/read/<ERP path>` and `/http/fcon/write/<ERP path>` pass calls on to the ERP's product,
price, sales order and material document APIs (odata.py). The integration layer checks a call against its iFlow's
allow-list before anything else: a path or method it does not pass, or every call while
`allow-list-refused` is on, is refused 403 in the integration layer's plain text. Then the sign-in, then
the iFlow's own description (`_info`, info.py), or the ERP's own answer: a read (with the sign-in's
security token when a GET asks for it, and a document's items or a product's related records with
`$expand`), a service's `$metadata` (metadata.py), a change of a product or a price (writes.py), or
a document posted (postings.py, decision 10). While `answer-lost` is on, the next document made is
answered 504 by the integration layer, as on its timeout, and the scenario switches itself off
(sap-s4-cpi-writes, design decision 9). Each answer says who gave it in `X-Fcon-Source`: `cpi`
for the integration layer, `sap` for the ERP (issue 124).
"""

import re
import secrets
import weakref
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC
from typing import Literal
from urllib.parse import parse_qs

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse

from fcon_simulator.erp.creation import listen as listen_for_creations
from fcon_simulator.erp.filters import passes, sort_key
from fcon_simulator.erp.info import ALLOW_LISTS, INFO, OLD_IFLOW, iflow_info
from fcon_simulator.erp.metadata import metadata_answer, metadata_service
from fcon_simulator.erp.odata import (
    ENTITY_SETS,
    PRODUCT_SET,
    EntitySet,
    Item,
    ODataError,
    compared_values,
    entity,
    entity_query,
    items_by_document,
    items_of,
    key_in_path,
    list_query,
    served_as_held,
    served_at,
    with_prices,
)
from fcon_simulator.erp.postings import post
from fcon_simulator.erp.sign_in import (
    TOKEN_LIFETIME_S,
    SignIn,
    SignIns,
    bearer_token,
    has_client_credentials,
)
from fcon_simulator.erp.writes import (
    CSRF_FETCH_FAILED,
    CSRF_HEADER,
    SESSION_COOKIE,
    Writer,
    hits_then_off,
    wants_security_token,
    write,
)
from fcon_simulator.kit import Scenario, SystemState

ALLOW_LIST_REFUSED = Scenario(  # applied below
    "allow-list-refused", "iFlow allow-list refused", description="403 from the integration layer, every call"
)
LAYER_REFUSAL = (
    "Forbidden: the integration flow does not allow this call."  # the integration layer's answer names no data
)
ANY_METHOD = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]  # all reach the allow-list
TARGET = re.compile(r"(?P<path>[^()]+)(?:\((?P<key>.*)\))?")  # an entity set, and a key in parentheses
SIGN_INS: weakref.WeakKeyDictionary[SystemState, SignIns] = weakref.WeakKeyDictionary()  # each state's, made once
NOT_SIGNED_IN = ODataError(401, "Sign in first: send a bearer token from /oauth/token.", {"WWW-Authenticate": "Bearer"})
ANSWER_LOST = Scenario(  # applied below (sap-s4-cpi-writes, design decision 9)
    "answer-lost",
    "Answer lost after posting",
    description="the next document is made, then 504 from the integration layer",
)
LAYER_TIMEOUT = "Gateway Timeout: the ERP did not answer in time."  # the integration layer's words, naming no data
POSTED = 201  # a document made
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
    listen_for_creations(state)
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
        if answer.status_code == POSTED and hits_then_off(state, ANSWER_LOST):
            return answered_by(LAYER, PlainTextResponse(LAYER_TIMEOUT, status_code=504))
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
    """What the call is for, when the iFlow's allow-list (info.py) passes it; else None.

    Its own description, a GET through either iFlow; a service's `$metadata`; or an entity set:
    a GET of its list or of one entity by key, a change (PATCH) of one entity, a post to its list.
    """
    if erp_path == INFO:
        return IflowInfo() if method == "GET" and iflow in ALLOW_LISTS else None
    found = TARGET.fullmatch(erp_path)
    if found is None or f"{method} {found.group('path')}" not in ALLOW_LISTS.get(iflow, ()):
        return None
    path, key = found.group("path", "key")
    service = metadata_service(path)
    if service is not None:
        return ServiceMetadata(service) if key is None else None
    if (method == "PATCH" and key is None) or (method == "POST" and key is not None):
        return None  # a change is of one entity; a post makes a document, in its list
    return Target(ENTITY_SETS[path], key)


def with_security_token(
    state: SystemState, signed_in: SignIn, request: Request, read: Callable[[], Response]
) -> Response:
    """The ERP's answer to a GET, `read()`, with the sign-in's security token and a new session when it asks for it (Fetch)."""
    if not wants_security_token(request):
        return read()
    if state.hits(CSRF_FETCH_FAILED.name):
        raise ODataError(500, "The security token could not be fetched.")
    answer = read()
    answer.headers[CSRF_HEADER] = signed_in.security_token
    answer.set_cookie(SESSION_COOKIE, secrets.token_urlsafe(16), path="/", httponly=True, samesite=None)
    return answer


def read(state: SystemState, target: Target, request: Request, base: str) -> JSONResponse:
    """The ERP's answer to a read: the list, or one entity with its version in the `ETag` header.

    Either way the data faults apply, as a list serves them (one entity is never served twice).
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
        one = served_at(state, entity_set, key)
        items = _items(state, entity_set, query.expand)
        body = entity(entity_set, one, base, query, None if items is None else items_of(entity_set, one.entry, items))
    return JSONResponse({"d": body}, headers={"ETag": one.version})


def _items(
    state: SystemState, entity_set: EntitySet, expand: frozenset[str]
) -> Mapping[tuple[str, ...], Sequence[Item]] | None:
    """A document's items by document, when the read expands them, each with its prices when it expands those; else None."""
    items = entity_set.items
    if items is None or not ({items.navigation, items.prices_path} & expand):
        return None
    by_document = items_by_document(state, items)
    if items.prices is not None and items.prices_path in expand:
        return with_prices(state, items.prices, by_document)
    return by_document


def _read_list(state: SystemState, entity_set: EntitySet, options: dict[str, str], base: str) -> JSONResponse:
    """The entities of `entity_set` the filter passes, in the order asked (else by key); every match unless $top says fewer."""
    query = list_query(options, entity_set)
    kind = entity_set.kind
    with state.lock:
        today = state.clock().astimezone(UTC).date()
        served = [served_as_held(state, kind, entry) for entry in state.served(kind.name)]
        chosen = [one for one in served if passes(query.where, compared_values(entity_set, one, today))]
        if query.order:
            in_order = sort_key(query.order, entity_set.compared)
            chosen.sort(key=lambda one: in_order(compared_values(entity_set, one, today)))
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
