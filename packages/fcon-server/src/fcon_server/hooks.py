"""The webhook receiver's route, `POST /hooks/<dataset's full name>` (webhooks decisions 1, 4 and 5; ADR 0043).

The gate opens `PREFIX` as it opens `/api/`: no session, cookie or form token is read; the
signature is the receiver's own check (`fcon_server.events.webhooks`). The body is read in chunks
and refused with 413 once it passes `LARGEST_REQUEST`, or at once when its `Content-Length` says
so. Every refusal before a good signature answers the same `401 {"error": "not-signed"}`, so a
stranger learns nothing; the reason goes to the log `fcon.webhooks` with the dataset as asked and
the request id, never a payload, signature or secret. After a good signature, an event the hub
cannot take answers 400 naming it by its place and saying why; the log names its place only, as
the reason can quote what the sender wrote. A request taken answers 202 with its counts.
"""

import logging
from dataclasses import replace
from typing import cast

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request

from fcon_server.connections.sealing import EncryptionKey
from fcon_server.events.envelope import BodyNotJsonError
from fcon_server.events.inbox import EventRefusedError
from fcon_server.events.webhooks import ACTOR, LARGEST_REQUEST, SIGNATURE_HEADER, NotSignedError, take_webhook
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

PREFIX = "/hooks/"  # what the gate opens to the receiver's own signature check

logger = logging.getLogger("fcon.webhooks")

NOT_SIGNED = {"error": "not-signed"}
TOO_LARGE = {"error": "too-large"}


async def _capped_body(request: Request) -> bytes | None:
    """The request's whole body, or None once it is larger than `LARGEST_REQUEST`, read no further."""
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > LARGEST_REQUEST:
        return None
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > LARGEST_REQUEST:
            return None
    return body


def router() -> APIRouter:
    """The receiver's one route."""
    routes = APIRouter()

    @routes.post(PREFIX + "{name}")
    async def receive(request: Request, name: str) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Takes a signed request's events into the dataset `name`'s inbox, or refuses it."""
        context = replace(cast(Context, request.state.context), actor=ACTOR)
        asked = f"a webhook request to {name!r} ({context.request_id})"
        body = await _capped_body(request)
        if body is None:
            logger.warning("refused %s: it is larger than %d bytes", asked, LARGEST_REQUEST)
            return JSONResponse(TOO_LARGE, status_code=413)
        store = cast(Store, request.app.state.store)
        key = cast(EncryptionKey | None, request.app.state.encryption_key)
        signature = request.headers.get(SIGNATURE_HEADER)
        try:
            counts = await run_in_threadpool(take_webhook, store, context, key, name, body, signature)
        except NotSignedError as refused:
            logger.warning("refused %s: %s", asked, refused.reason)
            return JSONResponse(NOT_SIGNED, status_code=401)
        except EventRefusedError as refused:  # the reason can quote the sender's field names: for the sender only
            logger.warning("refused %s: event %d was refused", asked, refused.number)
            return JSONResponse({"error": "event-refused", "message": str(refused)}, status_code=400)
        except BodyNotJsonError as refused:
            logger.warning("refused %s: its body is not an event object or a list of them", asked)
            return JSONResponse({"error": "event-refused", "message": str(refused)}, status_code=400)
        logger.info("took %s: %d taken, %d repeated", asked, counts.taken, counts.repeated)
        return JSONResponse({"taken": counts.taken, "repeated": counts.repeated}, status_code=202)

    return routes
