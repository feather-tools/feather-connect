"""The API's routes under `/api/v1/` (server-commands, design decisions 2, 3, 5 and 6).

Each route turns JSON into a call of its service and the service's dataclasses back into JSON;
the rules are the services'. The router puts `api_caller` on every route, so no route is reached
without a live token, and a route that takes a body checks the caller's right before reading
it. `ApiRoute` answers every refusal in the API's form. The gate opens
`PREFIX` to this check; no session or cookie is read here. The publish route
(package-registry, design decision 3) streams its body into the publish service, which runs in a
worker thread, as every store call does, off the event loop. The install route waits a bounded
time for its outcome, in a worker thread too (package-install, design decision 5). The switch route
switches a package's version, or cancels or restarts its switch (package-switch, design decision 7).
A flow's run is started as the dashboard's Run now starts one, and a run is shown whole (dev-loop, design
decision 3). The syncs route starts a sync by id or a force push (sync-by-id; issue 208). The deliveries'
and set-aside records' routes are in `fcon_server.api.deliveries` (#209).
"""

import asyncio
import logging
import re
from collections.abc import AsyncIterator, Iterator
from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect, Request
from starlette.responses import Response

from fcon_server.api import bodies, runs
from fcon_server.api.access import api_caller
from fcon_server.api.bodies import Body, Calling, allowed, store_of
from fcon_server.api.check import CheckFinding, ProjectToCheck, check_project
from fcon_server.api.deliveries import add_delivery_routes
from fcon_server.api.environment import Environment, is_plain_text, require_a_reason
from fcon_server.api.errors import ApiError, ApiRoute, bad_request
from fcon_server.api.status import Status, environment_status
from fcon_server.budgets.limits import ListedBudget, NewLimits, clear_limits, list_budgets, set_limits
from fcon_server.catalog.definitions import CodeValueError, NotDefinitionsError, read_definitions
from fcon_server.dashboard import actions
from fcon_server.dashboard.run_results import RunResult, run_result
from fcon_server.data_views import sync_answers_path
from fcon_server.delivery import deciding, holds
from fcon_server.delivery.hold_groups import By
from fcon_server.delivery.parts import Group, Kind, Part, group_of
from fcon_server.registry.indexes import Fetching
from fcon_server.registry.installing import InstallAsked, InstallShown, install, wait_for_install
from fcon_server.registry.publishing import Published, Registry, Upload, publish
from fcon_server.registry.removing import Removed, uninstall, withdraw
from fcon_server.registry.switching import PackageShown, cancel_switch, list_packages, restart_switch, switch
from fcon_server.store.tables import HOLD, PACKAGE_STATE, PUBLISHED_VERSION
from fcon_server.store.transaction import Store
from fcon_server.syncing import SyncAsked, sync_records
from fcon_server.syncing.answers import IdAnswer, SyncAnswers, sync_answers
from fcon_server.users.rights import Action, Caller, require_hold_approver

logger = logging.getLogger("fcon.api")

PREFIX = "/api/"  # what the gate opens to the API's own check (design decision 2)
LONGEST_FLOW_NAME = 300  # characters: a flow's full name asked for is never longer
LONGEST_VERSION = 64  # characters: a package version's number is never longer (package-registry)
CHECKSUM = re.compile("[0-9a-f]{64}")  # X-Fcon-Checksum: the package file's SHA-256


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
    require_hold_approver(store_of(request), caller)


def _part(body: dict[str, object]) -> Part:
    """The part of a hold the body names: a `rule`'s changes, a `group`'s, these `keys`', and of which `kinds`; 422 otherwise."""
    rule, keys = body.get("rule"), body.get("keys", [])
    if rule is not None and (not isinstance(rule, str) or not rule):
        raise bad_request("rule is not a rule's name", "Send the rule as the hold gives it, or leave it out.")
    if not isinstance(keys, list) or not all(isinstance(key, str) for key in cast(list[object], keys)):
        raise bad_request("keys is not a list of records' keys", 'Send ["<key>", ...], as the hold gives them.')
    return Part(rule, frozenset(cast(list[str], keys)), _group(body.get("group")), _kinds(body.get("kinds")))


def _group(given: object) -> Group | None:
    """The group a body names, as a hold shown by its field gives it; 422 for a text that names none."""
    named = group_of(given) if isinstance(given, str) else None
    if given is not None and named is None:
        raise bad_request("group is not a group of a hold", "Send the group as GET /holds/<id>?by=field gives it.")
    return named


def _kinds(given: object) -> frozenset[Kind] | None:
    """The kinds a body decides, None when it does not say; 422 for anything but `changes`, `deletes` or both."""
    if given is None:
        return None
    named = cast(list[object], given) if isinstance(given, list) else []
    if not named or any(each not in ("changes", "deletes") for each in named):
        raise bad_request("kinds is not a list of kinds", 'Send ["changes"], ["deletes"] or ["changes", "deletes"].')
    return frozenset(cast(list[Kind], named))


def _decide(  # noqa: PLR0913  # the request, who asks, of what environment, and what is decided
    request: Request, caller: Caller, environment: Environment, hold_id: UUID, body: dict[str, object], *, approve: bool
) -> deciding.Decided:
    """Decides the hold, or the part the body names, at the row version it names, with its reason where one is needed."""
    row_version = bodies.row_version(body, "the hold's row_version, as fcon holds --json gives it")
    part = _part(body)
    with_reason = bodies.with_reason(caller, body)
    require_a_reason(store_of(request), with_reason, environment, (HOLD, str(hold_id)))
    reason = with_reason.context.reason
    return deciding.decide(
        store_of(request), with_reason, hold_id, part, approve=approve, reason=reason, row_version=row_version
    )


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
        return {"budgets": list_budgets(store_of(request), caller)}

    @routes.post("/budgets/{name}")
    def set_budget(
        request: Request,
        caller: Calling,
        name: str,
        _: Annotated[None, Depends(allowed(Action.CHANGE_BUDGETS))],
        body: Body,
    ) -> ListedBudget:
        """Sets the limits the body gives of the budget `name`, with its reason, keeping the others."""
        return set_limits(store_of(request), bodies.with_reason(caller, body), environment, name, _limits(body))

    @routes.post("/budgets/{name}/clear")
    def clear_budget(
        request: Request,
        caller: Calling,
        name: str,
        _: Annotated[None, Depends(allowed(Action.CHANGE_BUDGETS))],
        body: Body,
    ) -> ListedBudget:
        """Clears every limit of the budget `name`, with the body's reason."""
        return clear_limits(store_of(request), bodies.with_reason(caller, body), environment, name)


async def _next_chunk(stream: AsyncIterator[bytes]) -> bytes | None:
    """The body's next chunk, or None at its end."""
    try:
        return await anext(stream)
    except StopAsyncIteration:
        return None


def _blocking_chunks(stream: AsyncIterator[bytes], loop: asyncio.AbstractEventLoop) -> Iterator[bytes]:
    """The request's body for a worker thread: each chunk awaited on the server's event loop, as it is asked for.

    So the publish service, which is sync like every store call, reads the body as it arrives,
    and the whole body is never held in memory.
    """
    while (chunk := asyncio.run_coroutine_threadsafe(_next_chunk(stream), loop).result()) is not None:
        if chunk:
            yield chunk


def _declared(request: Request) -> tuple[int, str]:
    """The body's declared length and checksum; raises `ApiError`, 411 without a length, 422 for a bad checksum."""
    length = request.headers.get("content-length", "")
    if not length.isdigit():
        raise ApiError(
            411, "length-required", "the request does not say its length", "Send the file with fcon publish."
        )
    checksum = request.headers.get("x-fcon-checksum", "")
    if not CHECKSUM.fullmatch(checksum):
        raise bad_request(
            "X-Fcon-Checksum is not the file's SHA-256 as 64 lower-case hex digits", "Send the file with fcon publish."
        )
    return int(length), checksum


async def _publish(request: Request, caller: Caller, environment: Environment, address: tuple[str, str]) -> Published:
    """Publishes the request's body as the package version `address` names, in a worker thread."""
    length, checksum = _declared(request)
    state = request.app.state
    registry = Registry(store_of(request), environment.name, state.encryption_key, cast(Fetching, state.fetching))
    body = _blocking_chunks(request.stream(), asyncio.get_running_loop())
    upload = Upload(address[0], address[1], checksum, length, body)
    try:
        return await run_in_threadpool(publish, registry, caller, upload)
    except ClientDisconnect:
        logger.warning("an upload of %s %s was cut off: it can be published again", *address)
        raise ApiError(400, "upload-cut-off", "the upload was cut off", "Publish it again.") from None


def _add_publishing(routes: APIRouter, environment: Environment) -> None:
    """Adds the registry's publish route to the API's routes (package-registry, design decision 3)."""

    @routes.put("/packages/{package}/{version}")
    async def publish_version(
        request: Request,
        caller: Calling,
        package: str,
        version: str,
        _: Annotated[None, Depends(allowed(Action.PUBLISH))],
    ) -> Published:
        """Publishes the package file the body streams, with its length and checksum in headers; no reason needed."""
        return await _publish(request, caller, environment, (package, version))


def _check_address(package: str, version: str = "") -> None:
    """Refuses (422) a package or version in the address longer than a version's number may be, or with a control character."""
    if not is_plain_text(package, LONGEST_VERSION) or not is_plain_text(version, LONGEST_VERSION):
        raise bad_request(
            f"the package or version is not a name: at most {LONGEST_VERSION} characters, no control character",
            "Give the package and version as fcon publish showed them.",
        )


def _install_asked(package: str, body: dict[str, object]) -> InstallAsked:
    """The install the body asks for: a `version` (a text; none or "" for the newest) and `trial`; 422 otherwise."""
    _check_address(package)
    version, trial = body.get("version"), body.get("trial", False)
    if version is not None and not is_plain_text(version, LONGEST_VERSION):
        raise bad_request(
            f"version is not a version's number: at most {LONGEST_VERSION} characters, no control character",
            "Give the version as fcon publish showed it, or none for the newest.",
        )
    if not isinstance(trial, bool):
        raise bad_request("trial is not true or false", "Send trial as true to let a trial version be chosen.")
    named = version if isinstance(version, str) and version else None
    return InstallAsked(package, named, trial)


def _add_installing(routes: APIRouter, environment: Environment) -> None:
    """Adds the routes that install, withdraw and uninstall a version (package-install, design decision 5)."""

    @routes.post("/packages/{package}/install")
    def install_version(
        request: Request,
        caller: Calling,
        package: str,
        _: Annotated[None, Depends(allowed(Action.INSTALL_VERSIONS))],
        body: Body,
    ) -> InstallShown:
        """Installs the version the body names, or the newest; answers once it is done, or after a bounded wait."""
        store = store_of(request)
        return wait_for_install(store, caller, install(store, caller, _install_asked(package, body)))

    @routes.post("/packages/{package}/{version}/withdraw")
    def withdraw_version(
        request: Request,
        caller: Calling,
        package: str,
        version: str,
        _: Annotated[None, Depends(allowed(Action.WITHDRAW_VERSIONS))],
        body: Body,
    ) -> Removed:
        """Withdraws the version, with the body's reason, which a protected environment needs."""
        _check_address(package, version)
        with_reason = bodies.with_reason(caller, body)
        require_a_reason(store_of(request), with_reason, environment, (PUBLISHED_VERSION, f"{package}/{version}"))
        return withdraw(store_of(request), with_reason, package, version)

    @routes.post("/packages/{package}/{version}/uninstall")
    def uninstall_version(
        request: Request,
        caller: Calling,
        package: str,
        version: str,
        _: Annotated[None, Depends(allowed(Action.UNINSTALL_VERSIONS))],
        body: Body,
    ) -> Removed:
        """Uninstalls the version, with the body's reason, which a protected environment needs."""
        _check_address(package, version)
        with_reason = bodies.with_reason(caller, body)
        require_a_reason(store_of(request), with_reason, environment, (PUBLISHED_VERSION, f"{package}/{version}"))
        return uninstall(store_of(request), with_reason, package, version)


def _flag(body: dict[str, object], name: str) -> bool:
    """The body's `name`, true or false, false when absent; raises `ApiError` (422) for anything else."""
    value = body.get(name, False)
    if not isinstance(value, bool):
        raise bad_request(f"{name} is not true or false", f"Send {name} as true, or leave it out.")
    return value


def _switch_asked(body: dict[str, object]) -> str | None:
    """What a switch's body asks: a `version` to switch to, or `cancel` or `restart` (None); exactly one; 422 otherwise."""
    version = body.get("version")
    cancel, restart = _flag(body, "cancel"), _flag(body, "restart")
    if version is not None and not (is_plain_text(version, LONGEST_VERSION) and version):
        raise bad_request(
            f"version is not a version's number: 1 to {LONGEST_VERSION} characters, no control character",
            "Give the version as fcon install showed it.",
        )
    if [version is not None, cancel, restart].count(True) != 1:
        raise bad_request("a switch asks for one of a version, cancel or restart", "Send one of them.")
    return version if isinstance(version, str) else None


def _switched(store: Store, caller: Caller, package: str, body: dict[str, object]) -> PackageShown:
    """Switches the package to the body's version, or cancels or restarts its switch, as the body asks."""
    version = _switch_asked(body)
    if version is not None:
        return switch(store, caller, package, version)
    if body.get("cancel"):
        return cancel_switch(store, caller, package)
    return restart_switch(store, caller, package)


def _add_switching(routes: APIRouter, environment: Environment) -> None:
    """Adds the routes that switch a package's version and list the packages (package-switch, design decision 7)."""

    @routes.get("/packages")
    def listed_packages(request: Request, caller: Calling) -> dict[str, list[PackageShown]]:
        """Every package, with its switched-on version and checksum and its switch in progress or failed."""
        return {"packages": list_packages(store_of(request), caller)}

    @routes.post("/packages/{package}/switch")
    def switch_package(
        request: Request,
        caller: Calling,
        package: str,
        _: Annotated[None, Depends(allowed(Action.SWITCH_VERSIONS))],
        body: Body,
    ) -> PackageShown:
        """Switches the package to the body's version, or cancels or restarts its switch, with the body's reason."""
        _check_address(package)
        _switch_asked(body)
        with_reason = bodies.with_reason(caller, body)
        require_a_reason(store_of(request), with_reason, environment, (PACKAGE_STATE, package))
        return _switched(store_of(request), with_reason, package, body)


def _add_holds(routes: APIRouter, environment: Environment) -> None:
    """Adds what an approver asks of holds: the list, one with what it would change, and its decision, whole or in part."""

    @routes.get("/holds")
    def listed_holds(request: Request, caller: Calling) -> dict[str, list[holds.HoldShown]]:
        """The tenant's holds, waiting ones first; for an approver."""
        return {"holds": holds.list_holds(store_of(request), caller)}

    @routes.get("/holds/{hold_id}")
    def shown_hold(
        request: Request,
        caller: Calling,
        hold_id: UUID,
        start: Annotated[str | None, Query(alias="from")] = None,
        by: By | None = None,
    ) -> dict[str, holds.HoldWithChanges]:
        """One hold with a page of what it would change, from the place an earlier page's `next` gave; for an approver.

        `by` asks for its groups too, by reason or by the route's group field. The values only with the right to see personal data.
        """
        return {"hold": holds.show_hold(store_of(request), caller, hold_id, start, by)}

    @routes.post("/holds/{hold_id}/approve")
    def approve(
        request: Request, caller: Calling, hold_id: UUID, _: Annotated[None, Depends(_approver)], body: Body
    ) -> deciding.Decided:
        """Approves the waiting hold, or the part the body names."""
        return _decide(request, caller, environment, hold_id, body, approve=True)

    @routes.post("/holds/{hold_id}/reject")
    def reject(
        request: Request, caller: Calling, hold_id: UUID, _: Annotated[None, Depends(_approver)], body: Body
    ) -> deciding.Decided:
        """Rejects the waiting hold, or the part the body names, with the body's reason."""
        return _decide(request, caller, environment, hold_id, body, approve=False)


def _texts(body: dict[str, object], name: str) -> list[str]:
    """The body's `name`, a list of texts, empty when absent; raises `ApiError` (422) for anything else."""
    value = body.get(name, [])
    if not isinstance(value, list) or not all(isinstance(each, str) for each in cast(list[object], value)):
        raise bad_request(f"{name} is not a list of texts", f'Send {name} as ["...", ...].')
    return cast(list[str], value)


def _sync_asked(name: str, body: dict[str, object]) -> SyncAsked:
    """The sync the body asks for: `ids`, `force`, `routes` (local or full names) and an optional `id`; 422 otherwise."""
    given = body.get("id")
    try:
        sync_id = None if given is None else UUID(str(given))
    except ValueError:
        raise bad_request("id is not a UUID", "Send the sync's own id as a UUID, or leave it out.") from None
    return SyncAsked(name, _texts(body, "ids"), _flag(body, "force"), _texts(body, "routes"), sync_id)


def _id_answer_body(answer: IdAnswer) -> dict[str, object]:
    """An id's answer as the API gives it: what it came to, its version, why, and each route's state."""
    return {
        "id": answer.id,
        "answer": answer.answer,
        "version": answer.version,
        "why": answer.why,
        "routes": [
            {"route": each.route, "state": each.state, "until": None if each.until is None else each.until.isoformat()}
            for each in answer.routes
        ],
    }


def sync_answers_body(sync: SyncAnswers) -> dict[str, object]:
    """A sync's answers as the API gives them: how it was asked, how many ids are answered of all, and each answer."""
    return {
        "id": str(sync.id),
        "dataset": sync.dataset,
        "force": sync.is_force,
        "routes": list(sync.routes),
        "reason": sync.reason,
        "answered": sync.answered,
        "of": len(sync.answers),
        "answers": [_id_answer_body(each) for each in sync.answers],
    }


def _add_syncs(routes: APIRouter) -> None:
    """Adds the routes that start a sync by id or a force push, and read its answers (sync-by-id; issue 208)."""

    @routes.post("/datasets/{name}/syncs", status_code=201)
    def start_sync(
        request: Request,
        response: Response,
        caller: Calling,
        name: str,
        _: Annotated[None, Depends(allowed(Action.SYNC_RECORDS))],
        body: Body,
    ) -> dict[str, str]:
        """Starts the sync the body asks for: 201, or 200 for an id sent again, with the sync's id and answers page."""
        asked = _sync_asked(name, body)
        started = sync_records(store_of(request), bodies.with_reason(caller, body), asked)
        if not started.is_new:
            response.status_code = 200
        return {"id": str(started.id), "url": sync_answers_path(name, started.id)}

    @routes.get("/datasets/{name}/syncs/{sync_id}")
    def sync_answers_of(request: Request, caller: Calling, name: str, sync_id: UUID) -> dict[str, object]:
        """The sync's answers; 404 for a sync that is not the dataset's, 403 for a viewer."""
        try:
            found = sync_answers(store_of(request), caller, name, sync_id)
        except LookupError:
            raise ApiError(
                404, "not-found", f"{name} has no sync {sync_id}", "Check the dataset and the sync's id."
            ) from None
        return sync_answers_body(found)


def _add_run_flows(routes: APIRouter, environment: Environment) -> None:
    """Adds the routes that start a flow's run by hand and show one run whole (dev-loop, design decision 3)."""

    @routes.post("/flows/{flow}/runs", status_code=201)
    def start_run(
        request: Request,
        caller: Calling,
        flow: str,
        _: Annotated[None, Depends(allowed(Action.RUN_FLOWS))],
        body: Body,
    ) -> dict[str, tuple[UUID, ...]]:
        """Starts a run by hand of the flow, one per row of its table of slices, with the body's reason; gives their ids."""
        if not is_plain_text(flow, LONGEST_FLOW_NAME):
            raise _not_a_flow_name()
        try:
            started = actions.run_now(store_of(request), bodies.with_reason(caller, body), environment, flow)
        except actions.NoSuchFlowError:
            raise ApiError(
                404, "no-such-flow", f"no flow {flow} is in the code", "Check the name: fcon status lists the flows."
            ) from None
        return {"runs": started}

    @routes.get("/runs/{run_id}")
    def one_run(request: Request, caller: Calling, run_id: UUID) -> RunResult:
        """The run whole: its counts, each route's deliveries, set-aside records and holds, and whether it is over."""
        return run_result(store_of(request), caller, run_id)


def _not_a_flow_name() -> ApiError:
    """The refusal of a flow no flow could be named."""
    return bad_request(
        f"flow is not a flow's full name: at most {LONGEST_FLOW_NAME} characters, no control character",
        "Give the flow's full name, as fcon status shows it.",
    )


def router(environment: Environment) -> APIRouter:
    """The API's routes, for the server's `environment`."""
    routes = APIRouter(prefix="/api/v1", dependencies=[Depends(api_caller)], route_class=ApiRoute)

    @routes.get("/status")
    def status(request: Request, caller: Calling) -> Status:
        """The environment's status."""
        return environment_status(store_of(request), caller, environment)

    @routes.get("/runs")
    def latest_runs(
        request: Request,
        caller: Calling,
        flow: str | None = None,
        limit: Annotated[int, Query(ge=1, le=runs.MOST)] = runs.LIMIT,
    ) -> dict[str, list[runs.ListedRun]]:
        """The latest runs, newest first, of every flow or of `flow`; 422 for a `flow` no flow could be named."""
        if flow is not None and not is_plain_text(flow, LONGEST_FLOW_NAME):
            raise _not_a_flow_name()
        return {"runs": runs.latest_runs(store_of(request), caller, flow=flow, limit=limit)}

    @routes.get("/tasks/{task_id}")
    def task(request: Request, caller: Calling, task_id: UUID) -> runs.ShownTask:
        """A task, its state and its row version."""
        return runs.task(store_of(request), caller, task_id)

    @routes.post("/tasks/{task_id}/retry")
    def retry(
        request: Request,
        caller: Calling,
        task_id: UUID,
        _: Annotated[None, Depends(allowed(Action.RETRY_TASKS))],
        body: Body,
    ) -> runs.ShownTask:
        """Requeues a failed task at the row version the body names, with its reason; on the switched-on version if asked."""
        row_version = bodies.row_version(body)
        moved = _flag(body, "on_switched_on_version")
        with_reason = bodies.with_reason(caller, body)
        return runs.retry(
            store_of(request), with_reason, environment, task_id, row_version, on_switched_on_version=moved
        )

    @routes.post("/check")
    def check(
        request: Request, caller: Calling, _: Annotated[None, Depends(allowed(Action.CHECK_PROJECT))], body: Body
    ) -> dict[str, list[CheckFinding]]:
        """What the environment finds wrong with the project the body sends."""
        return {"findings": check_project(store_of(request), caller, environment, _project(body))}

    _add_run_flows(routes, environment)
    _add_holds(routes, environment)
    _add_budget_routes(routes, environment)
    _add_publishing(routes, environment)
    _add_installing(routes, environment)
    _add_switching(routes, environment)
    _add_syncs(routes)
    add_delivery_routes(routes, environment)

    return routes
