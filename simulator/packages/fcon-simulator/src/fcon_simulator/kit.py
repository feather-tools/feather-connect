"""The kit: everything a simulated system's package uses, in one import (design decision 2).

A simulated system's module (`fcon_simulator.<system>`) builds its `SimulatedSystem` from these names and
writes its routes against `SystemState`; `simulator/README.md` walks through one. Besides the names
it gathers, the kit gives a system's routes two helpers to check what a program sends. A plug-in
whose own setting cannot be used raises `SettingsError` from its system function, and the
simulator refuses to start, saying what is wrong and what to do.
"""

from datetime import UTC, datetime
from typing import cast

from fastapi import Request

from fcon_simulator.entries import AlreadyThere, Entry, EntryKind, Field, Making, NotFound, Refusal
from fcon_simulator.scenarios import COMMON_SCENARIOS, Answer, Scenario, json_answer
from fcon_simulator.settings import SettingsError
from fcon_simulator.state import MAX_ENTRIES, Change, Deletion, Event, Setting, SystemState
from fcon_simulator.system import SimulatedSystem

__all__ = [
    "COMMON_SCENARIOS",
    "MAX_ENTRIES",
    "AlreadyThere",
    "Answer",
    "Change",
    "Deletion",
    "Entry",
    "EntryKind",
    "Event",
    "Field",
    "Making",
    "NotFound",
    "Refusal",
    "Scenario",
    "Setting",
    "SettingsError",
    "SimulatedSystem",
    "SystemState",
    "json_answer",
    "json_object",
    "parse_time",
]


async def json_object(request: Request) -> dict[str, object]:
    """The request's body as a JSON object, or a Refusal (422) saying it is not one."""
    try:
        body: object = await request.json()
    except ValueError:
        raise Refusal("The body is not JSON.") from None
    if not isinstance(body, dict):
        raise Refusal("The body must be a JSON object.")
    return cast(dict[str, object], body)


def parse_time(text: str) -> datetime:
    """A time a program sent, in ISO 8601 (UTC when it names no zone), or a Refusal (422)."""
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        raise Refusal(f"{text!r} is not a time in ISO 8601, such as 2027-01-31T08:00:00Z.") from None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
