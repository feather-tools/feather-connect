"""Each system's hand-written OpenAPI description against the calls it really answers, so the two cannot drift.

A route of a system's router is one operation, method and path, except the ERP's one catch-all route
for its iFlows: that one stands for every call its allow-list passes, which this test lists from the
allow-list itself (erp/info.py, erp/iflows.py): each entity set with a key in parentheses or without, each
iFlow's own description (`_info`) and each service's `$metadata` that passes.
"""

import json
import re
from typing import Any, cast

import pytest
from fastapi.routing import APIRoute

from fcon_simulator.erp import erp_system
from fcon_simulator.erp.iflows import ANY_METHOD, allowed_call
from fcon_simulator.erp.info import ALLOW_LISTS, INFO
from fcon_simulator.erp.metadata import METADATA_SERVICES, metadata_path
from fcon_simulator.erp.odata import ENTITY_SETS
from fcon_simulator.erp.webhook import EVENT
from fcon_simulator.kit import SimulatedSystem, SystemState
from fcon_simulator.pos import system as pos_system

IFLOW_ROUTE = "/http/fcon/{iflow}/{erp_path:path}"  # the ERP's catch-all, which the allow-list narrows
OPERATIONS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")  # OpenAPI's method keys
VENDOR_WORDS = re.compile(r"\b(sap|zakya|zoho|cpi|s/4)\b", re.IGNORECASE)

Operation = tuple[str, str]  # a method in capitals, and a path as the description writes it


def description(system: SimulatedSystem) -> dict[str, Any]:
    """The system's OpenAPI document, read from its module."""
    assert system.api_description is not None
    return cast("dict[str, Any]", json.loads(system.api_description.read_text(encoding="utf-8")))


def described(document: dict[str, Any]) -> set[Operation]:
    """Every operation the document's paths name."""
    paths = cast("dict[str, dict[str, Any]]", document["paths"])
    return {(method.upper(), path) for path, item in paths.items() for method in item if method in OPERATIONS}


def iflow_calls() -> set[Operation]:
    """Every call the ERP's iFlow allow-list passes, written as the description writes it."""
    calls: set[Operation] = set()
    for iflow in (*ALLOW_LISTS, "unknown"):
        for method in ANY_METHOD:
            for own_path in (INFO, *(metadata_path(service) for service in METADATA_SERVICES)):
                if allowed_call(iflow, method, own_path):
                    calls.add((method, f"/http/fcon/{iflow}/{own_path}"))
            for entity_set in ENTITY_SETS.values():
                base = f"/http/fcon/{iflow}/{entity_set.path}"
                if allowed_call(iflow, method, entity_set.path):
                    calls.add((method, base))
                if allowed_call(iflow, method, f"{entity_set.path}('X')"):
                    calls.add((method, f"{base}({path_key(entity_set.keys)})"))
    return calls


def served(system: SimulatedSystem) -> set[Operation]:
    """Every operation the system's router answers, the ERP's catch-all listed call by call."""
    operations: set[Operation] = set()
    for route in system.routes(SystemState(system)).routes:
        assert isinstance(route, APIRoute)
        if route.path == IFLOW_ROUTE:
            operations |= iflow_calls()
        else:
            assert route.methods is not None
            operations |= {(method, route.path) for method in route.methods}
    return operations


def path_key(names: tuple[str, ...]) -> str:
    """A key in a path as the description writes it: `'{Product}'`, or each field named when there are several."""
    if len(names) == 1:
        return f"'{{{names[0]}}}'"
    return ",".join(f"{name}='{{{name}}}'" for name in names)


SYSTEMS = {"erp-1": lambda: erp_system({}), "pos-1": pos_system}


@pytest.mark.parametrize("name", SYSTEMS)
def test_a_systems_description_names_every_call_it_answers_and_no_other(name: str) -> None:
    system = SYSTEMS[name]()

    assert described(description(system)) == served(system)


def test_the_erps_catch_all_is_listed_call_by_call() -> None:
    calls = iflow_calls()

    assert len(calls) == 30  # five sets read in two iFlows, whole and one; two changed, two posted; _info, $metadata
    assert ("GET", "/http/fcon/read/_info") in calls
    assert ("GET", "/http/fcon/write/sap/opu/odata/sap/API_PRODUCT_SRV/$metadata") in calls
    assert ("PATCH", "/http/fcon/write/sap/opu/odata/sap/API_PRODUCT_SRV/A_Product('{Product}')") in calls
    assert ("POST", "/http/fcon/write/sap/opu/odata/sap/API_SALES_ORDER_SRV/A_SalesOrder") in calls
    one_material_document = (
        "/http/fcon/read/sap/opu/odata/sap/API_MATERIAL_DOCUMENT_SRV/"
        "A_MaterialDocumentHeader(MaterialDocumentYear='{MaterialDocumentYear}',MaterialDocument='{MaterialDocument}')"
    )
    assert ("GET", one_material_document) in calls
    assert not any(path.startswith("/http/fcon/unknown/") for _method, path in calls)


@pytest.mark.parametrize("name", SYSTEMS)
def test_a_systems_description_is_openapi_3_1_under_its_title(name: str) -> None:
    system = SYSTEMS[name]()
    document = description(system)

    assert document["openapi"] == "3.1.0"
    assert document["info"]["title"] == system.title


@pytest.mark.parametrize("name", SYSTEMS)
def test_every_described_call_says_what_it_does_and_how_it_answers(name: str) -> None:
    document = description(SYSTEMS[name]())
    items = [*cast("dict[str, Any]", document["paths"]).values(), *document.get("webhooks", {}).values()]
    operations = [item[method] for item in items for method in item if method in OPERATIONS]

    assert operations
    for operation in operations:
        assert operation["summary"]
        assert not VENDOR_WORDS.search(operation["summary"])
        assert operation["responses"]


def test_the_erp_describes_the_event_it_sends_and_the_pos_none() -> None:
    assert set(description(erp_system({})).get("webhooks", {})) == {EVENT}
    assert not description(pos_system()).get("webhooks")


def erp_answers(method: str, path: str) -> set[str]:
    """Every status ERP 1 can answer a call with, beside the kit's common failure scenarios (erp/iflows.py).

    Any call through an iFlow: 403 from the allow-list, 401 without a sign-in. An iFlow's own
    description: nothing else. A service's `$metadata`: 500 when the security token cannot be
    fetched. A GET of an entity set through either iFlow: 400 for a query option it does not take,
    500 when the security token it fetches cannot be fetched, and 404 for one entity it does not
    hold. A PATCH: 400, 404, 412, 428. A POST: 400, and 504 when its answer is lost after posting.
    """
    if path == "/oauth/token":
        return {"200", "400", "401"}
    if path.endswith("/_info"):
        return {"200", "401", "403"}
    if path.endswith("/$metadata"):
        return {"200", "401", "403", "500"}
    one = path.endswith(")")
    if method == "GET":
        return {"200", "400", "401", "403", "500"} | ({"404"} if one else set())
    if method == "PATCH":
        return {"204", "400", "401", "403", "404", "412", "428"}
    return {"201", "400", "401", "403", "504"}


def test_each_erp_call_lists_every_status_it_can_answer_and_no_other() -> None:
    paths = cast("dict[str, dict[str, Any]]", description(erp_system({}))["paths"])

    for path, item in paths.items():
        for method in (name for name in item if name in OPERATIONS):
            assert set(item[method]["responses"]) == erp_answers(method.upper(), path), (method, path)


def test_each_erp_get_takes_the_security_token_fetch_and_answers_the_token() -> None:
    paths = cast("dict[str, dict[str, Any]]", description(erp_system({}))["paths"])
    gets = [item["get"] for path, item in paths.items() if "get" in item and not path.endswith("/_info")]

    assert len(gets) == 24
    for get in gets:
        assert {"$ref": "#/components/parameters/csrfFetch"} in get["parameters"], get["operationId"]
        assert "X-CSRF-Token" in get["responses"]["200"]["headers"], get["operationId"]


def test_the_erps_description_says_what_it_holds() -> None:
    info = description(erp_system({}))["info"]["description"]

    assert all(words in info for words in ("products", "prices", "sales orders", "material documents"))
