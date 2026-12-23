"""A route's preconditions, asked of each piece it would send (approval-gate, decision 1; `fcon_core`).

A precondition is a function of the flow's own, attached with `@route.needs_approval`, that says
whether a person must approve a change. It is the only part of the approval gate that runs with the
package's code; what follows from its answer is judged outside (`core.gate`). Only those asked for
are run: one an operator switched off can't fail a delivery. One that raises fails the block, as a
transform does, so an error is never taken for a yes or a no. Never sends anything itself.
"""

from collections.abc import Mapping, Sequence

from fcon_sdk.approval import Precondition
from fcon_sdk.changes import Change
from fcon_sdk.connectors import Context
from fcon_sdk.core.gate_policy import RULE
from fcon_sdk.declarations import Route
from fcon_sdk.errors import FlowCodeError


def declared(route: Route, names: Sequence[str]) -> dict[str, Precondition]:
    """The route's preconditions of these names, by name; raises `FlowCodeError` for one the route doesn't have."""
    for name in names:
        if name not in route.preconditions:
            raise FlowCodeError(
                "precondition-not-declared",
                f"route {route.local_name}",
                f"the route has no precondition {name}",
                f"Install the package version that declares it, or switch the rule off: {RULE}{name}.",
            )
    return {name: route.preconditions[name] for name in names}


def saying_yes(preconditions: Mapping[str, Precondition], piece: Change, ctx: Context) -> frozenset[str]:
    """The names of the preconditions that say a person must approve the piece, as the route would send it.

    The error of one that raises is logged on `ctx.log` by its kind only, never a record or a key
    (they can hold personal data), then raised.
    """
    said: set[str] = set()
    for name, precondition in preconditions.items():
        try:
            if precondition.function(piece):
                said.add(name)
        except Exception as err:
            ctx.log.warning("the precondition %s failed with %s", name, type(err).__name__)
            raise
    return frozenset(said)
