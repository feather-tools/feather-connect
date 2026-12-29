"""POS 1, a light, generic simulated point of sale (light-simulator, issue 243).

Serves its bills, each with its lines, and takes the items and prices a program sends it, in the
plain JSON of json_api.py, behind a refresh-token sign-in (tokens.py); openapi.json describes each
call (kept in step by a test). `system()` is what the entry point `pos-1` in the group
`fcon_simulator.systems` gives the app.
"""

from importlib.resources import files

from fcon_simulator.json_api import COMMON_ANSWERS
from fcon_simulator.kit import SimulatedSystem
from fcon_simulator.pos.kinds import BILL_LINES, BILLS, ITEMS, PRICES
from fcon_simulator.pos.routes import routes
from fcon_simulator.tokens import ACCESS_TOKENS_EXPIRED, REFRESH_REFUSED


def system() -> SimulatedSystem:
    """POS 1, as the entry point gives it to the app."""
    return SimulatedSystem(
        name="pos-1",
        title="POS 1",
        serves=(BILLS, BILL_LINES),
        receives=(ITEMS, PRICES),
        routes=routes,
        starting_set=files(__package__) / "starting_set.json",
        scenarios=(ACCESS_TOKENS_EXPIRED, REFRESH_REFUSED),
        answers=COMMON_ANSWERS,
        api_description=files(__package__) / "openapi.json",
    )
