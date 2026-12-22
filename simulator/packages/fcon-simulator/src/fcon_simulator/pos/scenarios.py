"""POS 1's own failure scenarios, beside the kit's common ones (design decisions 3, 4 and 7).

None has an answer of its own: the POS's routes ask the state whether each applies and act on it.
"""

from fcon_simulator.kit import Scenario

# Every access token given so far expires at the next POS 1 call after a test switches it on (tokens.py).
ACCESS_TOKENS_EXPIRED = Scenario(
    "access-tokens-expired", "Access tokens expired", description="401 until a new access token is got"
)
REFRESH_REFUSED = Scenario(  # tokens.py
    "refresh-refused", "Refresh token refused", description="400 invalid_code from the token address"
)
RECORD_REFUSED = Scenario(  # items.py
    "record-refused", "Record refused (validation)", description="400, an item is refused and not kept"
)
DAY_LIMIT_REACHED = Scenario(  # routes.py
    "day-limit-reached", "Daily limit reached", description="429 until midnight UTC"
)

POS_SCENARIOS = (ACCESS_TOKENS_EXPIRED, REFRESH_REFUSED, RECORD_REFUSED, DAY_LIMIT_REACHED)
