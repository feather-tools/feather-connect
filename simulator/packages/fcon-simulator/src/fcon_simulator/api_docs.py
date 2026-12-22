"""What a simulated system's description of its API (its OpenAPI document) says, as the API tab lists it.

`api_calls` reads the document a system ships (`SimulatedSystem.api_description`) into one row per
call: its method, its path and what it does (the operation's summary), in the document's order,
then each webhook it sends. `short_path` shortens a long path for the page, keeping its first and
last parts, as the calls table does too. A document that is not an OpenAPI object is a mistake in
the system's module, refused loudly.
"""

import json
from dataclasses import dataclass
from importlib.resources.abc import Traversable
from typing import cast

METHODS = ("get", "put", "post", "patch", "delete")  # in the order an API tab lists one path's calls
KEPT_FIRST = 3  # path segments a shortened path keeps at its start
KEPT_LAST = 2  # and at its end
TO_THE_HUB = "to the hub address"  # where a webhook goes, as the API tab says it


@dataclass(frozen=True)
class ApiCall:
    """A call the API tab lists: its method (upper case), its path, and what it does."""

    method: str
    path: str
    summary: str


def api_calls(description: Traversable) -> tuple[ApiCall, ...]:
    """Every call the OpenAPI document `description` describes, then every webhook it sends."""
    document = json.loads(description.read_text("utf-8"))
    if not isinstance(document, dict) or "paths" not in document:
        raise ValueError(f"{description.name} is not an OpenAPI document: it has no paths.")
    root = cast(dict[str, object], document)
    calls = _operations(cast(dict[str, dict[str, object]], root["paths"]), None)
    webhooks = cast(dict[str, dict[str, object]], root.get("webhooks", {}))
    return calls + _operations(webhooks, TO_THE_HUB)


def _operations(paths: dict[str, dict[str, object]], path_text: str | None) -> tuple[ApiCall, ...]:
    """The operations of `paths`, one per method; each path shown as `path_text` when given (a webhook's)."""
    return tuple(
        ApiCall(method.upper(), path_text or path, str(cast(dict[str, object], item[method]).get("summary", "")))
        for path, item in paths.items()
        for method in METHODS
        if method in item
    )


def short_path(path: str) -> str:
    """`path` as the page shows it: a path of many segments keeps its first and last ones, "…" between.

    "/http/fcon/read/a/b/c/SERVICE/Set" reads "/http/fcon/read/…/SERVICE/Set"; the query, if any, stays.
    """
    route, mark, query = path.partition("?")
    segments = route.split("/")[1:]
    if len(segments) <= KEPT_FIRST + KEPT_LAST + 1:
        return path
    kept = [*segments[:KEPT_FIRST], "…", *segments[-KEPT_LAST:]]
    return "/" + "/".join(kept) + mark + query
