"""The server reading a load check's answer (package-install, design decision 3; #64 round 1).

A worker loads a package version's code in a process of its own and sends back what it printed:
the version's definitions, as `fcon build` writes them for the catalog. That code is the
package's, so the answer is untrusted: it is read here, in the server, as JSON within 1 MB and a
depth of 64, then as definitions (`fcon_server.catalog.definitions`, every name under the
package's own), which must be the version being installed and switch no flow on, since every new
flow starts switched off (R2.3). Whether a name belongs to another package needs the catalog,
so `fcon_server.registry.installing` checks it.
"""

import json
from typing import cast

from fcon_server.catalog.definitions import (
    LARGEST,
    CodeValueError,
    NotDefinitionsError,
    PackageDefinitions,
    read_definitions,
)
from fcon_server.catalog.known_settings import Kind
from fcon_server.registry.install_refusals import InstallRefusedError

MOST_DEPTH = 64  # levels of nested lists and objects in an answer (#64 round 1: JSON with caps)
_FIX_THE_CODE = "Fix the package's code so fcon build passes, then publish a new version."


def _refused(problem: str, fix: str = _FIX_THE_CODE) -> InstallRefusedError:
    """The load check's refusal."""
    return InstallRefusedError("load", problem, fix)


def _depth(value: object) -> int:
    """How deeply lists and objects nest in `value`: 0 for a plain value. Counted without recursion."""
    deepest = 0
    waiting: list[tuple[object, int]] = [(value, 0)]
    while waiting:
        item, depth = waiting.pop()
        deepest = max(deepest, depth)
        if isinstance(item, dict):
            waiting += [(each, depth + 1) for each in cast(dict[str, object], item).values()]
        elif isinstance(item, list):
            waiting += [(each, depth + 1) for each in cast(list[object], item)]
    return deepest


def _parsed(raw: bytes) -> object:
    """The answer as JSON: at most `LARGEST` bytes, UTF-8, nested at most `MOST_DEPTH` deep."""
    if len(raw) > LARGEST:
        raise _refused("its answer is larger than 1 MB")
    try:
        data: object = json.loads(raw.decode("utf-8"))
    except UnicodeDecodeError:
        raise _refused("its answer is not UTF-8") from None
    except json.JSONDecodeError as err:
        raise _refused(f"its answer is not JSON ({err.msg} at line {err.lineno})") from None
    except RecursionError:  # nested deeper than the parser's stack
        raise _refused(f"its answer is nested deeper than {MOST_DEPTH} levels") from None
    except ValueError:  # an integer longer than Python reads from text (sys.get_int_max_str_digits)
        raise _refused("its answer is not JSON (a number in it is too long)") from None
    if _depth(data) > MOST_DEPTH:
        raise _refused(f"its answer is nested deeper than {MOST_DEPTH} levels")
    return data


def _switched_on(definitions: PackageDefinitions) -> str | None:
    """The first flow whose code switches it on, or None."""
    return next(
        (each.name for each in definitions.definitions if each.kind is Kind.FLOW and each.settings.get("on") == "on"),
        None,
    )


def read_answer(raw: bytes, package: str, version: str) -> PackageDefinitions:
    """The definitions a load check of `package` `version` answered with, once read and checked.

    Raises `InstallRefusedError` ("load") for an answer over its caps, not JSON or not
    definitions, for another package or version, or switching a flow on.
    """
    try:
        definitions = read_definitions(_parsed(raw))
    except (NotDefinitionsError, CodeValueError) as err:
        raise _refused(f"what the code declares is wrong: {err}") from None
    if (definitions.package, definitions.version) != (package, version):
        raise _refused(
            f"the load check answered for {definitions.package} {definitions.version}, not {package} {version}"
        )
    if (flow := _switched_on(definitions)) is not None:
        raise _refused(
            f"the code switches the flow {flow} on; every flow starts switched off",
            "Leave the on setting out of the flow's code: an operator switches a flow on.",
        )
    return definitions
