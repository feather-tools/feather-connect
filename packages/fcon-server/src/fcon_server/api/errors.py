"""The API's one form for every refusal (server-commands, design decision 2): `{"error": {"code", "message", "fix"}}`.

`ApiRoute` is the route class of every API route: whatever a route or its dependencies raise
that the services define (not allowed, no reason, not found, changed by someone else, a task that
cannot move, a budget's limits refused, a refused publish, install, withdraw, uninstall or switch, a retry of a
version no longer installed, a refused sync, the database out of reach) or FastAPI's own refusal of a parameter becomes that form,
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
from fcon_server.delivery.acting import NeedsWhyError
from fcon_server.delivery.deciding import (
    DecisionNeedsReasonError,
    HoldDecidedError,
    MixedApprovalError,
    NoSuchHoldError,
    NotDecidedInPartError,
)
from fcon_server.delivery.ledger import StateMoveError as LedgerMoveError
from fcon_server.delivery.operating import OperationRefusedError
from fcon_server.delivery.parts import NothingOfItWaitsError
from fcon_server.engine.errors import StateMoveError
from fcon_server.registry.install_refusals import VersionActionRefusedError
from fcon_server.registry.refusals import PublishRefusedError
from fcon_server.registry.retries import NotInstalledError
from fcon_server.store.errors import ChangedBySomeoneElseError, NotFoundError, StoreError
from fcon_server.syncing import SyncRefusedError
from fcon_server.users.rights import GrantMissingError, MayOnlyPublishError, NotAllowedError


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


_HOLD_ERRORS = (
    GrantMissingError,
    NoSuchHoldError,
    NothingOfItWaitsError,
    NotDecidedInPartError,
    DecisionNeedsReasonError,
    MixedApprovalError,
    HoldDecidedError,
)


def _hold_error(err: Exception) -> ApiError:
    """The API's refusal of a hold's decision, one of `_HOLD_ERRORS`: no right, no such hold, no such part, or decided already."""
    if isinstance(err, GrantMissingError):
        return ApiError(
            403, "not-allowed", str(err), "Ask an administrator for a token with the right to decide holds."
        )
    if isinstance(err, NoSuchHoldError):
        return ApiError(404, "not-found", str(err), "Check the id: fcon holds lists them.")
    if isinstance(err, NothingOfItWaitsError):
        return ApiError(404, "nothing-waits", str(err), "See what waits: fcon holds show <hold>.")
    if isinstance(err, NotDecidedInPartError):
        return ApiError(422, "decided-whole", str(err), "Decide it without --rule, --group, --key or --kind.")
    if isinstance(err, DecisionNeedsReasonError):
        return ApiError(422, "needs-a-reason", str(err), "Say why with --reason.")
    if isinstance(err, MixedApprovalError):
        return ApiError(
            422,
            "mixed-approval",
            str(err),
            "Approve --kind changes, then --kind deletes, or name both: --kind changes --kind deletes.",
        )
    return ApiError(409, "hold-decided", str(err), "See the holds: fcon holds.")


def _change_refused(err: NeedsAReasonError | LimitsRefusedError) -> ApiError:
    """The API's refusal of a change: no reason in a protected environment, or a budget's limits not taken."""
    if isinstance(err, NeedsAReasonError):
        return ApiError(422, "needs-a-reason", str(err), "Say why with --reason.")
    return ApiError(422, "limits-refused", str(err), "See fcon budgets set --help for the names and limits taken.")


def _move_refused(err: StateMoveError | NeedsWhyError | OperationRefusedError | LedgerMoveError) -> ApiError:
    """The API's refusal of a move: a task's retry the engine refuses, or a delivery's or set-aside record's move.

    422 for a move without the reason it needs, else 409, saying why.
    """
    if isinstance(err, StateMoveError):
        return ApiError(409, "not-retryable", str(err), "See the task's run: fcon runs.")
    if isinstance(err, NeedsWhyError):
        return ApiError(422, "needs-a-reason", str(err), "Say why with --reason.")
    return ApiError(409, "move-refused", str(err), "See the delivery as it is now: fcon deliveries show <id>.")


def _not_allowed(err: NotAllowedError) -> ApiError:
    """The API's refusal of a caller without the right: the least role, or a publishing token's limit."""
    if isinstance(err, MayOnlyPublishError):
        return ApiError(403, "not-allowed", err.needs, "Use a token that is not limited to publishing.")
    return ApiError(403, "not-allowed", err.needs, "Ask an administrator for a token with that role.")


def _store_error(err: StoreError) -> ApiError:
    """The API's refusal for a store's error: not found, changed by someone else, or the database out of reach."""
    if isinstance(err, NotFoundError):
        return ApiError(404, "not-found", "nothing of this tenant has that id", "Check the id: fcon runs lists them.")
    if isinstance(err, ChangedBySomeoneElseError):
        return ApiError(409, "changed-by-someone-else", "it changed since it was read", "Read it again, then retry.")
    return ApiError(503, "database-unavailable", "the server cannot reach its database", "Try again later.")


# A refused publish's status by its check (package-registry, design decision 3).
_PUBLISH_STATUS = {"size": 413, "quota": 413, "rate": 429, "version": 409, "index": 502}


def publish_status(err: PublishRefusedError) -> int:
    """The status of a refused publish, by its check: the API's, and the Packages page's."""
    return _PUBLISH_STATUS.get(err.check, 422)


def _publish_refused(err: PublishRefusedError) -> ApiError:
    """The API's refusal of a publish: the status its check takes, the code `publish-<check>`, the problem and fix."""
    return ApiError(publish_status(err), f"publish-{err.check}", err.problem, err.fix)


def _version_refused(err: VersionActionRefusedError) -> ApiError:
    """The API's refusal of an install, withdraw or uninstall: 404 for no such version, else 409; code `<action>-<reason>`."""
    return ApiError(404 if err.reason == "not-found" else 409, f"{err.action}-{err.reason}", err.problem, err.fix)


def _registry_refused(err: PublishRefusedError | VersionActionRefusedError | NotInstalledError) -> ApiError:
    """The API's refusal of a publish, an install, withdraw, uninstall or switch, or a retry of a version no longer installed."""
    if isinstance(err, PublishRefusedError):
        return _publish_refused(err)
    if isinstance(err, VersionActionRefusedError):
        return _version_refused(err)
    return ApiError(409, "retry-not-installed", err.problem, err.fix)


# A refused sync's status and code by its check (sync-by-id; issue 208).
_SYNC_REFUSAL = {
    "dataset": (404, "not-found"),
    "fetch": (422, "not-synced-by-id"),
    "reason": (422, "needs-a-reason"),
    "request": (409, "sync-of-another-dataset"),
}


def _sync_refused(err: SyncRefusedError) -> ApiError:
    """The API's refusal of a sync: 422 for its ids or routes, a reason missing or a dataset it can't fetch, 404, or 409."""
    status, code = _SYNC_REFUSAL.get(err.check, (422, "bad-request"))
    return ApiError(status, code, err.problem, err.fix)


def as_api_error(err: Exception) -> ApiError | None:
    """The API's refusal for an error a service or FastAPI raised; None for anything else, a bug."""
    if isinstance(err, ApiError):
        return err
    if isinstance(err, RequestValidationError):
        return _parameter_refused(err)
    if isinstance(err, NotAllowedError):
        return _not_allowed(err)
    if isinstance(err, (PublishRefusedError, VersionActionRefusedError, NotInstalledError)):
        return _registry_refused(err)
    if isinstance(err, _HOLD_ERRORS):
        return _hold_error(err)
    if isinstance(err, (NeedsAReasonError, LimitsRefusedError)):
        return _change_refused(err)
    if isinstance(err, SyncRefusedError):
        return _sync_refused(err)
    if isinstance(err, (StateMoveError, NeedsWhyError, OperationRefusedError, LedgerMoveError)):
        return _move_refused(err)
    if isinstance(err, StoreError):
        return _store_error(err)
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
