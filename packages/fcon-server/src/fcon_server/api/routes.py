"""The API's routes under `/api/v1/` (server-commands, design decisions 2, 3, 5 and 6).

Each route turns JSON into a call of its service and the service's dataclasses back into JSON;
the rules are the services'. The router puts `api_caller` on every route, so no route is reached
without a live token, and a route that takes a body checks the caller's right before reading
it. `ApiRoute` answers every refusal in the API's form. The gate opens
`PREFIX` to this check; no session or cookie is read here.
"""

import re
from collections.abc import Callable
from dataclasses import replace
from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from starlette.requests import Request

from fcon_server.api import runs
from fcon_server.api.access import api_caller, json_body
from fcon_server.api.check import CheckFinding, ProjectToCheck, check_project
from fcon_server.api.environment import LONGEST_REASON, Environment
from fcon_server.api.errors import ApiRoute, bad_request
from fcon_server.api.status import Status, environment_status
from fcon_server.budgets.limits import ListedBudget, NewLimits, clear_limits, list_budgets, set_limits
from fcon_server.catalog.definitions import CodeValueError, NotDefinitionsError, read_definitions
from fcon_server.delivery import holds
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Action, Caller, require, require_hold_approver

PREFIX = "/api/"  # what the gate opens to the API's own check (design decision 2)
CONTROL = re.compile("[\x00-\x1f]")  # C0 controls: Postgres refuses NUL in a text, and none belongs in a name or reason
LONGEST_FLOW_NAME = 300  # characters: a flow's full name asked for is never longer

type Calling = Annotated[Caller, Depends(api_caller)]
type Body = Annotated[dict[str, object], Depends(json_body)]


def _store(request: Request) -> Store:
    """The app's store."""
    return cast(Store, request.app.state.store)


def _allowed(action: Action) -> Callable[[Request, Caller], None]:
    """A dependency refusing a caller whose role is below `action`'s, put before the body's.

    So a caller without the right gets 403 whatever it sends, before its body is read; the
    service checks again, as it does for every caller.
    """

    def allowed(request: Request, caller: Calling) -> None:
        """Raises `NotAllowedError` (403, audited) when the caller may not take `action`."""
        require(_store(request), caller, action)

    return allowed


def _row_version(body: dict[str, object]) -> int:
    """The body's `row_version`, a whole number; raises `ApiError` (422) for anything else."""
    row_version = body.get("row_version")
    if not isinstance(row_version, int) or isinstance(row_version, bool):
        raise bad_request("row_version is not a whole number", "Send the task's row_version, as fcon runs gives it.")
    return row_version


def _is_plain_text(value: object, longest: int) -> bool:
    """Whether `value` is a text of at most `longest` characters, with no control character in it."""
    return isinstance(value, str) and len(value) <= longest and not CONTROL.search(value)


def _with_reason(caller: Caller, body: dict[str, object]) -> Caller:
    """The caller with the body's `reason` in its context, for the change's audit record.

    Raises `ApiError` (422) for a reason that is not text, holds a control character, or is longer
    than `LONGEST_REASON`.
    """
    reason = body.get("reason")
    if reason is not None and not _is_plain_text(reason, LONGEST_REASON):
        raise bad_request(
            f"reason is not a text of at most {LONGEST_REASON} characters, with no control character",
            "Say why in a sentence, on one line.",
        )
    return replace(caller, context=replace(caller.context, reason=reason))


def _project(body: dict[str, object]) -> ProjectToCheck:
    """The project the body sends: its `catalog`, and `settings`, each dataset's or route's settings given values.

    Raises `ApiError` (422) when the catalog is not a package version's definitions, or the
    settings are not lists of names by full name.
    """
    try:
        definitions = read_definitions(body.get("catalog"))
    except (NotDefinitionsError, CodeValueError) as err:
        raise bad_request(
            f"the catalog is not a package's definitions: {err}", "Send what fcon build writes."
        ) from None
    settings: object = body.get("settings", {})
    lists = cast(dict[str, object], settings) if isinstance(settings, dict) else None
    if lists is None or not all(isinstance(names, list) for names in lists.values()):
        raise bad_request("settings is not a list of names for each name", 'Send {"<full name>": ["<setting>", ...]}.')
    given = {name: frozenset(map(str, cast(list[object], names))) for name, names in lists.items()}
    return ProjectToCheck(definitions, given)


def _approver(request: Request, caller: Calling) -> None:
    """A dependency refusing a caller who may not decide holds (403, audited), before the body is read."""
    require_hold_approver(_store(request), caller)


def _decide(
    request: Request, caller: Caller, hold_id: UUID, body: dict[str, object], *, approve: bool
) -> holds.Decided:
    """Decides the hold with the body's reason, which a decision needs."""
    reason = _with_reason(caller, body).context.reason
    if not reason:
        raise bad_request("a decision needs a reason", "Say why with --reason.")
    return holds.decide(_store(request), caller, hold_id, approve=approve, reason=reason)


def _limits(body: dict[str, object]) -> NewLimits:
    """The limits the body gives: each window's calls and the reserved percent, whole numbers or left out.

    Raises `ApiError` (422) for a value that is not a whole number; the budget service checks the rest.
    """
    values: dict[str, int | None] = {}
    for column in ("per_second", "per_minute", "per_hour", "per_day", "reserved_percent"):
        value = body.get(column)
        if value is not None and (not isinstance(value, int) or isinstance(value, bool)):
            raise bad_request(f"{column} is not a whole number", "Send each limit as a whole number, or leave it out.")
        values[column] = value
    return NewLimits(**values)


def _add_budget_routes(routes: APIRouter, environment: Environment) -> None:
    """Adds the budgets' routes (call-budgets, design decision 2): the list, and an operator's set and clear."""

    @routes.get("/budgets")
    def budgets(request: Request, caller: Calling) -> dict[str, list[ListedBudget]]:
        """Every budget the code names, an operator set or a take counted, with its limits and calls used now."""
        return {"budgets": list_budgets(_store(request), caller)}

    @routes.post("/budgets/{name}")
    def set_budget(
        request: Request,
        caller: Calling,
        name: str,
        _: Annotated[None, Depends(_allowed(Action.CHANGE_BUDGETS))],
        body: Body,
    ) -> ListedBudget:
        """Sets the limits the body gives of the budget `name`, with its reason, keeping the others."""
        return set_limits(_store(request), _with_reason(caller, body), environment, name, _limits(body))

    @routes.post("/budgets/{name}/clear")
    def clear_budget(
        request: Request,
        caller: Calling,
        name: str,
        _: Annotated[None, Depends(_allowed(Action.CHANGE_BUDGETS))],
        body: Body,
    ) -> ListedBudget:
        """Clears every limit of the budget `name`, with the body's reason."""
        return clear_limits(_store(request), _with_reason(caller, body), environment, name)


def router(environment: Environment) -> APIRouter:
    """The API's routes, for the server's `environment`."""
    routes = APIRouter(prefix="/api/v1", dependencies=[Depends(api_caller)], route_class=ApiRoute)

    @routes.get("/status")
    def status(request: Request, caller: Calling) -> Status:
        """The environment's status."""
        return environment_status(_store(request), caller, environment)

    @routes.get("/runs")
    def latest_runs(
        request: Request,
        caller: Calling,
        flow: str | None = None,
        limit: Annotated[int, Query(ge=1, le=runs.MOST)] = runs.LIMIT,
    ) -> dict[str, list[runs.ListedRun]]:
        """The latest runs, newest first, of every flow or of `flow`; 422 for a `flow` no flow could be named."""
        if flow is not None and not _is_plain_text(flow, LONGEST_FLOW_NAME):
            raise bad_request(
                f"flow is not a flow's full name: at most {LONGEST_FLOW_NAME} characters, no control character",
                "Give the flow's full name, as fcon status shows it.",
            )
        return {"runs": runs.latest_runs(_store(request), caller, flow=flow, limit=limit)}

    @routes.get("/tasks/{task_id}")
    def task(request: Request, caller: Calling, task_id: UUID) -> runs.ShownTask:
        """A task, its state and its row version."""
        return runs.task(_store(request), caller, task_id)

    @routes.post("/tasks/{task_id}/retry")
    def retry(
        request: Request,
        caller: Calling,
        task_id: UUID,
        _: Annotated[None, Depends(_allowed(Action.RETRY_TASKS))],
        body: Body,
    ) -> runs.ShownTask:
        """Requeues a failed task at the row version the body names, with its reason."""
        row_version = _row_version(body)
        return runs.retry(_store(request), _with_reason(caller, body), environment, task_id, row_version)

    @routes.get("/holds")
    def listed_holds(request: Request, caller: Calling) -> dict[str, list[holds.HoldShown]]:
        """The tenant's holds, waiting ones first; for an approver."""
        return {"holds": holds.list_holds(_store(request), caller)}

    @routes.post("/holds/{hold_id}/approve")
    def approve(
        request: Request, caller: Calling, hold_id: UUID, _: Annotated[None, Depends(_approver)], body: Body
    ) -> holds.Decided:
        """Approves the waiting hold, with the body's reason."""
        return _decide(request, caller, hold_id, body, approve=True)

    @routes.post("/holds/{hold_id}/reject")
    def reject(
        request: Request, caller: Calling, hold_id: UUID, _: Annotated[None, Depends(_approver)], body: Body
    ) -> holds.Decided:
        """Rejects the waiting hold, with the body's reason."""
        return _decide(request, caller, hold_id, body, approve=False)

    @routes.post("/check")
    def check(
        request: Request, caller: Calling, _: Annotated[None, Depends(_allowed(Action.CHECK_PROJECT))], body: Body
    ) -> dict[str, list[CheckFinding]]:
        """What the environment finds wrong with the project the body sends."""
        return {"findings": check_project(_store(request), caller, environment, _project(body))}

    _add_budget_routes(routes, environment)
    return routes
