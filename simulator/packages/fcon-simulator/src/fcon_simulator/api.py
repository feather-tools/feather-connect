"""The control API (design decision 6): JSON under `/api/systems`, what the control page does, for tests.

It also serves each system's description of its own API (`<name>/openapi.json`): here, not under
`/systems/<name>/`, so reading it is not a call to the system, logged and open to its faults.

Each route reads what was sent, hands it to the control service and answers with the system's
state as JSON. A refusal answers with its status and what is wrong (the app's Refusal handler).
"""

from fastapi import APIRouter, Request, Response

from fcon_simulator.control import Control
from fcon_simulator.entries import Entry, NotFound
from fcon_simulator.kit import json_object
from fcon_simulator.state import Call, Event, SystemState


def address(state: SystemState) -> str:
    """The path a program reaches the system at."""
    return f"/systems/{state.system.name}/"


def summary(state: SystemState) -> dict[str, object]:
    """A system in the list: its name, title, address and mode."""
    return {"name": state.system.name, "title": state.system.title, "address": address(state), "mode": state.mode}


def whole_state(state: SystemState) -> dict[str, object]:
    """Everything the control page shows of a system, as JSON."""
    mix = state.mix
    return {
        **summary(state),
        "flaky": state.flaky,
        "automatic": {
            "interval_seconds": mix.interval_seconds,
            "adds": mix.adds,
            "changes": mix.changes,
            "deletes": mix.deletes,
        },
        "scenarios": [
            {
                "name": one.name,
                "label": one.label,
                "description": one.description,
                "on": state.setting(one.name).on,
                "share": state.setting(one.name).share,
            }
            for one in state.scenarios
        ],
        "serves": {kind.name: state.entries(kind.name) for kind in state.system.serves},
        "received": {kind.name: state.received(kind.name) for kind in state.system.receives},
        "calls": [call_json(call) for call in state.calls()],
        "events": [event_json(event) for event in state.events()],
    }


def call_json(call: Call) -> dict[str, object]:
    """A call the system answered, as JSON; with `headers` when its system names some to keep."""
    answered: dict[str, object] = {
        "at": call.at.isoformat(),
        "method": call.method,
        "path": call.path,
        "status": call.status,
        "answer": call.answer,
        "milliseconds": call.milliseconds,
    }
    if call.headers:
        answered["headers"] = dict(call.headers)
    return answered


def event_json(event: Event) -> dict[str, object]:
    """An event the system sent, as JSON."""
    return {"at": event.at.isoformat(), "event": event.event, "key": event.key, "answer": event.answer}


async def _body(request: Request) -> dict[str, object]:
    """The request's JSON object, or an empty one when it sent no body."""
    if not await request.body():
        return {}
    return await json_object(request)


def routes(control: Control) -> APIRouter:
    """The control API's routes, on the control service `control`."""
    router = APIRouter(prefix="/api/systems")
    _system_routes(router, control)
    _scenario_routes(router, control)
    _entry_routes(router, control)
    return router


def _system_routes(router: APIRouter, control: Control) -> None:
    """The routes that read a system and its description of its API, set its mode, make rounds and reset it."""

    @router.get("")
    async def list_systems() -> list[dict[str, object]]:
        """Every running system, with its address and mode."""
        return [summary(state) for state in control.systems()]

    @router.get("/{name}")
    async def read_system(name: str) -> dict[str, object]:
        """One system's whole state."""
        return whole_state(control.state(name))

    @router.put("/{name}/mode")
    async def set_mode(name: str, request: Request) -> dict[str, object]:
        """Switch the system's mode, with automatic mode's mix."""
        return whole_state(control.set_mode(name, await _body(request)))

    @router.post("/{name}/automatic/rounds")
    async def make_rounds(name: str, request: Request) -> dict[str, object]:
        """Make rounds of automatic changes now."""
        return whole_state(control.make_rounds(name, await _body(request)))

    @router.get("/{name}/openapi.json")
    async def read_api_description(name: str) -> Response:
        """The system's description of its API, an OpenAPI 3.1 document, as its module ships it."""
        state = control.state(name)
        description = state.system.api_description
        if description is None:
            raise NotFound(f"{state.system.title} has no description of its API.")
        return Response(description.read_bytes(), media_type="application/json")

    @router.post("/{name}/reset")
    async def reset(name: str, request: Request) -> dict[str, object]:
        """Reset the system to its starting set, from a seed."""
        return whole_state(control.reset(name, await _body(request)))


def _scenario_routes(router: APIRouter, control: Control) -> None:
    """The routes that set the failure scenarios: the flaky calls switch, every scenario at once, or one."""

    @router.put("/{name}/flaky")
    async def set_flaky(name: str, request: Request) -> dict[str, object]:
        """Switch the system's flaky calls on or off: off, none of its failure scenarios applies."""
        return whole_state(control.set_flaky(name, await _body(request)))

    @router.put("/{name}/scenarios")
    async def set_every_scenario(name: str, request: Request) -> dict[str, object]:
        """Switch every failure scenario on or off, or give each the same share of calls."""
        return whole_state(control.set_every_scenario(name, await _body(request)))

    @router.put("/{name}/scenarios/{scenario}")
    async def set_scenario(name: str, scenario: str, request: Request) -> dict[str, object]:
        """Switch a failure scenario on or off, for a share of calls."""
        return whole_state(control.set_scenario(name, scenario, await _body(request)))


def _entry_routes(router: APIRouter, control: Control) -> None:
    """The routes that add, change and delete entries, and read what was sent, the calls and the events.

    An entry's key is the rest of the path (`{key:path}`), so a key may hold a slash ("%2F").
    """

    @router.post("/{name}/entries/{kind}", status_code=201)
    async def add_entry(name: str, kind: str, request: Request) -> Entry:
        """Add an entry."""
        return control.add_entry(name, kind, await _body(request))

    @router.put("/{name}/entries/{kind}/{key:path}")
    async def change_entry(name: str, kind: str, key: str, request: Request) -> Entry:
        """Change an entry's fields."""
        return control.change_entry(name, kind, key, await _body(request))

    @router.delete("/{name}/entries/{kind}/{key:path}", status_code=204)
    async def delete_entry(name: str, kind: str, key: str) -> Response:
        """Delete an entry."""
        control.delete_entry(name, kind, key)
        return Response(status_code=204)

    @router.get("/{name}/received/{kind}")
    async def read_received(name: str, kind: str) -> dict[str, list[Entry]]:
        """What the system was sent, of one kind."""
        return {kind: control.state(name).received(kind)}

    @router.get("/{name}/calls")
    async def read_calls(name: str) -> dict[str, list[dict[str, object]]]:
        """The calls the system answered, newest first."""
        return {"calls": [call_json(call) for call in control.state(name).calls()]}

    @router.get("/{name}/events")
    async def read_events(name: str) -> dict[str, list[dict[str, object]]]:
        """The events the system sent, newest first."""
        return {"events": [event_json(event) for event in control.state(name).events()]}
