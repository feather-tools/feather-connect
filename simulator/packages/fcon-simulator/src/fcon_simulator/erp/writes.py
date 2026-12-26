"""Changes through the write iFlow: the security token, the version, the body (design decisions 4 and 5, A5).

A PATCH of one entity must send its sign-in's security token (the ERP's CSRF token), else 403 with
`X-CSRF-Token: Required` (always while `csrf-token-expired` is on, once after `csrf-token-expired-once`
is switched on, which then switches itself off), and the version it read in `If-Match`, else 428, or 412 when the entity
has changed since. Its body names non-key fields only, each checked (an amount, a three-letter
currency, a date as `/Date(ms)/` or ISO 8601), and a price may not end before it starts once the
change is made; a value it cannot take is 400. The change answers
204 with the new version. Called by iflows.py once the allow-list and the sign-in have passed.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, cast

from fastapi import Request, Response
from fastapi.responses import JSONResponse

from fcon_simulator.erp.dates import EPOCH
from fcon_simulator.erp.odata import ODataError, error_answer, held
from fcon_simulator.erp.sign_in import SignIn, SignIns
from fcon_simulator.kit import EntryKind, Refusal, Scenario, SystemState

CSRF_HEADER = "X-CSRF-Token"
CSRF_REFUSED = "CSRF token validation failed"  # the ERP's own words
# These three are applied by the iFlows' routes.
STALE_ETAG = Scenario("stale-etag", "Stale ETag", description="412 on a change, as if changed meanwhile")
CSRF_FETCH_FAILED = Scenario("csrf-fetch-failed", "CSRF token fetch failed", description="500, and no token")
CSRF_TOKEN_EXPIRED = Scenario("csrf-token-expired", "CSRF token expired", description="403 on a change")
CSRF_TOKEN_EXPIRED_ONCE = Scenario(  # sap-s4-cpi-writes, design decision 9
    "csrf-token-expired-once", "CSRF token expired once", description="403 on the next change, then off"
)
SESSION_COOKIE = "SAP_SESSIONID_ERP1_100"  # the session a token fetch sets, as the ERP's is named; never checked
CURRENCY = re.compile(r"[A-Z]{3}")
CURRENCY_FIELDS = frozenset({"ConditionCurrency"})
VALIDITY = ("ConditionValidityStartDate", "ConditionValidityEndDate")  # a price's first and last day
ODATA_DATE = re.compile(r"/Date\((-?[0-9]{1,15})(?:[+-][0-9]{4})?\)/")  # an Edm.DateTime as a program sends it


def wants_security_token(request: Request) -> bool:
    """Whether a GET asks for the security token (`X-CSRF-Token: Fetch`)."""
    return request.headers.get(CSRF_HEADER, "").lower() == "fetch"


def csrf_refusal() -> JSONResponse:
    """The ERP's answer to a write without the right security token."""
    return error_answer(403, CSRF_REFUSED, {CSRF_HEADER: "Required"})


@dataclass(frozen=True)
class Writer:
    """Who writes: the system's sign-ins, and the one the PATCH was sent with."""

    sign_ins: SignIns
    signed_in: SignIn


async def write(state: SystemState, writer: Writer, kind: EntryKind, key: str, request: Request) -> Response:
    """Change the entity `key` of `kind` as the PATCH `request` asks."""
    if not has_security_token(state, writer, request):
        return csrf_refusal()
    changes = await _changes(request, kind)
    version_read = request.headers.get("if-match")
    if version_read is None:
        raise ODataError(428, "Send the version read, in If-Match.")
    with state.lock:
        if state.hits(STALE_ETAG.name) or held(state, kind, key).version != version_read:
            raise ODataError(412, "The entity was changed by someone else since it was read.")
        try:
            _check_validity({**state.entry(kind.name, key), **kind.parse(changes, partial=True)})
            state.change(kind.name, key, changes)
        except Refusal as refusal:
            raise ODataError(400, str(refusal)) from None
        return Response(status_code=204, headers={"ETag": held(state, kind, key).version})


def has_security_token(state: SystemState, writer: Writer, request: Request) -> bool:
    """Whether the write sends its sign-in's security token; while it has expired, never, and it is renewed."""
    if state.hits(CSRF_TOKEN_EXPIRED.name) or hits_then_off(state, CSRF_TOKEN_EXPIRED_ONCE):
        writer.sign_ins.renew_security_token(writer.signed_in)
        return False
    return request.headers.get(CSRF_HEADER) == writer.signed_in.security_token


def hits_then_off(state: SystemState, scenario: Scenario) -> bool:
    """Whether `scenario` applies to this call; when it does, it is switched off, so it acts once per switch-on."""
    with state.lock:
        if not state.hits(scenario.name):
            return False
        state.set_scenario(scenario.name, replace(state.setting(scenario.name), on=False))
        return True


def _check_validity(changed: Mapping[str, object]) -> None:
    """Refuse an entity, as it would be once changed, that ends before it starts (a price; a product has no validity)."""
    starts, ends = (changed.get(name) for name in VALIDITY)
    if starts is not None and ends is not None and str(ends) < str(starts):  # ISO days sort as text
        raise Refusal("A price cannot end (Valid to) before it starts (Valid from).")


async def json_body(request: Request) -> dict[str, object]:
    """The body of a PATCH or a POST: a JSON object, else an ODataError (400)."""
    try:
        body: object = await request.json()
    except ValueError:
        raise ODataError(400, "The body is not JSON.") from None
    if not isinstance(body, dict):
        raise ODataError(400, "The body must be a JSON object.")
    return cast(dict[str, Any], body)  # JSON's keys are text


async def _changes(request: Request, kind: EntryKind) -> dict[str, object]:
    """The fields a PATCH body changes, each a non-key field of `kind`; dates sent as /Date(ms)/ made ISO days."""
    body = await json_body(request)
    fields = {field.name: field for field in kind.fields}
    changes: dict[str, object] = {}
    for name, value in body.items():
        field = fields.get(name)
        if field is None:
            raise ODataError(400, f"{kind.label} have no field {name!r} to change.")
        if field.name == kind.key:
            raise ODataError(400, f"The {field.label} of an entity cannot change.")
        changes[name] = plain_value(name, field.kind, value)
    return changes


def plain_value(name: str, field_kind: str, value: object) -> object:
    """A value as the kit's fields take it: a /Date(ms)/ date as an ISO day (400 outside the calendar); a currency checked."""
    if name in CURRENCY_FIELDS and not (isinstance(value, str) and CURRENCY.fullmatch(value)):
        raise ODataError(400, f"{name} must be a currency code of three capital letters, such as INR.")
    found = ODATA_DATE.fullmatch(value) if field_kind == "date" and isinstance(value, str) else None
    if found is None:
        return value
    try:
        return (EPOCH + timedelta(milliseconds=int(found.group(1)))).date().isoformat()
    except ValueError, OverflowError, OSError:  # before the year 1 or after 9999
        raise ODataError(400, f"{name} must be a date from the year 1 to 9999, not {value!r}.") from None
