"""Each system's hand-written OpenAPI description against the calls it really answers, so the two cannot drift.

A route of a system's router is one operation, method and path; the description must name each
one and no other, say what it does and how it answers, and name no vendor system.
"""

import json
import re
from collections.abc import Callable
from typing import Any, cast

import pytest
from fastapi.routing import APIRoute

from fcon_simulator.erp import system as erp_system
from fcon_simulator.kit import SimulatedSystem, SystemState
from fcon_simulator.pos import system as pos_system

OPERATIONS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")  # OpenAPI's method keys
VENDOR_WORDS = re.compile(r"\b(sap|zakya|zoho|cpi|s/4|odata|iflow)\b", re.IGNORECASE)
SYSTEMS: dict[str, Callable[[], SimulatedSystem]] = {"erp-1": erp_system, "pos-1": pos_system}

Operation = tuple[str, str]  # a method in capitals, and a path as the description writes it


def description(system: SimulatedSystem) -> dict[str, Any]:
    """The system's OpenAPI document, read from its module."""
    assert system.api_description is not None
    return cast("dict[str, Any]", json.loads(system.api_description.read_text(encoding="utf-8")))


def operations(document: dict[str, Any]) -> dict[Operation, dict[str, Any]]:
    """Every operation the document's paths name, by method and path."""
    paths = cast("dict[str, dict[str, Any]]", document["paths"])
    return {
        (method.upper(), path): item[method] for path, item in paths.items() for method in item if method in OPERATIONS
    }


def served(system: SimulatedSystem) -> set[Operation]:
    """Every operation the system's router answers."""
    found: set[Operation] = set()
    for route in system.routes(SystemState(system)).routes:
        assert isinstance(route, APIRoute) and route.methods is not None
        found |= {(method, route.path) for method in route.methods}
    return found


@pytest.mark.parametrize("name", SYSTEMS)
def test_a_systems_description_names_every_call_it_answers_and_no_other(name: str) -> None:
    system = SYSTEMS[name]()

    assert set(operations(description(system))) == served(system)


@pytest.mark.parametrize("name", SYSTEMS)
def test_a_systems_description_is_openapi_3_1_under_its_title(name: str) -> None:
    system = SYSTEMS[name]()
    document = description(system)

    assert (document["openapi"], document["info"]["title"]) == ("3.1.0", system.title)


@pytest.mark.parametrize("name", SYSTEMS)
def test_every_described_call_says_what_it_does_and_how_it_answers(name: str) -> None:
    for operation in operations(description(SYSTEMS[name]())).values():
        assert operation["summary"]
        assert operation["responses"]


@pytest.mark.parametrize("name", SYSTEMS)
def test_a_description_names_no_vendor_system(name: str) -> None:
    document = SYSTEMS[name]().api_description

    assert document is not None and VENDOR_WORDS.search(document.read_text(encoding="utf-8")) is None


@pytest.mark.parametrize("name", SYSTEMS)
def test_every_api_call_says_it_needs_a_token(name: str) -> None:
    for (_method, path), operation in operations(description(SYSTEMS[name]())).items():
        if path.startswith("/api/"):
            assert "401" in operation["responses"], path


@pytest.mark.parametrize("name", SYSTEMS)
def test_the_token_address_answers_a_token_or_an_error(name: str) -> None:
    token = operations(description(SYSTEMS[name]()))["POST", "/oauth/token"]

    assert {"200", "400"} <= set(token["responses"])
