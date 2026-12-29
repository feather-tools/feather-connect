"""ERP 1, a light, generic simulated ERP (light-simulator, issue 243).

Serves its materials and their prices, and takes the sales a program posts, in the plain JSON of
json_api.py, behind a client-credentials sign-in (tokens.py); openapi.json describes each call
(kept in step by a test). `system()` is what the entry point `erp-1` in the group
`fcon_simulator.systems` gives the app.
"""

from importlib.resources import files

from fcon_simulator.erp.kinds import MATERIALS, PRICES, SALE_LINES, SALES
from fcon_simulator.erp.routes import routes
from fcon_simulator.json_api import COMMON_ANSWERS
from fcon_simulator.kit import SimulatedSystem
from fcon_simulator.tokens import ACCESS_TOKENS_EXPIRED


def system() -> SimulatedSystem:
    """ERP 1, as the entry point gives it to the app."""
    return SimulatedSystem(
        name="erp-1",
        title="ERP 1",
        serves=(MATERIALS, PRICES),
        receives=(SALES, SALE_LINES),
        routes=routes,
        starting_set=files(__package__) / "starting_set.json",
        scenarios=(ACCESS_TOKENS_EXPIRED,),
        answers=COMMON_ANSWERS,
        api_description=files(__package__) / "openapi.json",
    )
