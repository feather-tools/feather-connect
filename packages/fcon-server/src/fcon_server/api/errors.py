"""The API's one form for every refusal (server-commands, design decision 2): `{"error": {"code", "message", "fix"}}`.

`ApiRoute` is the route class of every API route: whatever a route or its dependencies raise
that the services define (not allowed, no reason, not found, changed by someone else, a task that
cannot move, a budget's limits refused, the database out of reach) or FastAPI's own refusal of a parameter becomes that form,
with its status code, in this one place. A bug stays a bug: it reaches the server's error page.
"""

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from fcon_server.api.environment import NeedsAReasonError
from fcon_server.budgets.limits import LimitsRefusedError
from fcon_server.delivery.holds import HoldDecidedError, NoSuchHoldError
from fcon_server.engine.errors import StateMoveError
from fcon_server.store.errors import ChangedBySomeoneElseError, NotFoundError, StoreError
from fcon_server.users.rights import GrantMissingError, NotAllowedError


class ApiError(Exception):
    """A refusal the API answers with `status`: what kind (`code`), what is wrong, and what to do about it."""

    def __init__(self, status: int, code: str, message: str, fix: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.fix = fix

    def response(self) -> Response:
        """The refusal as the API answers it."""
        error = {"code": self.code, "message": self.message, "fix": self.fix}
        return JSONResponse({"error": error}, status_code=self.status)


def bad_request(message: str, fix: str) -> ApiError:
    """The refusal of a request whose parameters or body are not of the API's form."""
    return ApiError(422, "bad-request", message, fix)


def _parameter_refused(err: RequestValidationError) -> ApiError:
    """FastAPI's refusal of a parameter, as the API's: the first parameter refused and why."""
    first = err.errors()[0]
    where = ".".join(str(part) for part in first["loc"][1:])
    return bad_request(f"{where}: {first['msg']}", "See docs/server-commands.md for the API's parameters.")


def _hold_error(err: GrantMissingError | NoSuchHoldError | HoldDecidedError) -> ApiError:
    """The API's refusal of a hold's decision: no right to decide, no such hold, or decided already."""
    if isinstance(err, GrantMissingError):
        return ApiError(
            403, "not-allowed", str(err), "Ask an administrator for a token with the right to decide holds."
        )
    if isinstance(err, NoSuchHoldError):
        return ApiError(404, "not-found", str(err), "Check the id: fcon holds lists them.")
    return ApiError(409, "hold-decided", str(err), "See the holds: fcon holds.")


def _change_refused(err: NeedsAReasonError | LimitsRefusedError) -> ApiError:
    """The API's refusal of a change: no reason in a protected environment, or a budget's limits not taken."""
    if isinstance(err, NeedsAReasonError):
        return ApiError(422, "needs-a-reason", str(err), "Say why with --reason.")
    return ApiError(422, "limits-refused", str(err), "See fcon budgets set --help for the names and limits taken.")


def as_api_error(err: Exception) -> ApiError | None:
    """The API's refusal for an error a service or FastAPI raised; None for anything else, a bug."""
    if isinstance(err, ApiError):
        return err
    if isinstance(err, RequestValidationError):
        return _parameter_refused(err)
    if isinstance(err, NotAllowedError):
        return ApiError(403, "not-allowed", err.needs, "Ask an administrator for a token with that role.")
    if isinstance(err, (GrantMissingError, NoSuchHoldError, HoldDecidedError)):
        return _hold_error(err)
    if isinstance(err, (NeedsAReasonError, LimitsRefusedError)):
        return _change_refused(err)
    if isinstance(err, NotFoundError):
        return ApiError(404, "not-found", "nothing of this tenant has that id", "Check the id: fcon runs lists them.")
    if isinstance(err, ChangedBySomeoneElseError):
        return ApiError(409, "changed-by-someone-else", "it changed since it was read", "Read it again, then retry.")
    if isinstance(err, StateMoveError):
        return ApiError(409, "not-retryable", str(err), "See the task's run: fcon runs.")
    if isinstance(err, StoreError):
        return ApiError(503, "database-unavailable", "the server cannot reach its database", "Try again later.")
    return None


class ApiRoute(APIRoute):
    """A route whose refusals are answered in the API's form, by `as_api_error`."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        """FastAPI's handler of the route, its refusals turned into the API's answers."""
        handler = super().get_route_handler()

        async def answer(request: Request) -> Response:
            """The route's answer, or the API's refusal for what it raised."""
            try:
                return await handler(request)
            except Exception as err:  # each kind is sorted by as_api_error; any other is raised again
                refusal = as_api_error(err)
                if refusal is None:
                    raise
                return refusal.response()

        return answer
