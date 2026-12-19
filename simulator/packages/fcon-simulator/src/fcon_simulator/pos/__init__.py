"""POS 1, a module of the simulator app (issue 133, openspec change pos-simulator).

Answers a program at `/systems/pos-1/` the way POS 1 does: a refresh token traded for access
tokens, the invoices it serves, and the items and prices it is sent; openapi.json describes each
call (kept in step by a test). `system()` is what the entry
point `pos-1` in the group `fcon_simulator.systems` gives the app.
"""

from importlib.resources import files

from fcon_simulator.kit import SimulatedSystem
from fcon_simulator.pos.answers import COMMON_ANSWERS
from fcon_simulator.pos.invoices import INVOICES
from fcon_simulator.pos.items import ITEMS_SENT, PRICES_SENT
from fcon_simulator.pos.routes import routes
from fcon_simulator.pos.scenarios import POS_SCENARIOS


def system() -> SimulatedSystem:
    """POS 1, as the entry point gives it to the app."""
    return SimulatedSystem(
        name="pos-1",
        title="POS 1",
        serves=(INVOICES,),
        receives=(ITEMS_SENT, PRICES_SENT),
        routes=routes,
        starting_set=files(__package__) / "starting_set.json",
        scenarios=POS_SCENARIOS,
        answers=COMMON_ANSWERS,
        api_description=files(__package__) / "openapi.json",
    )
