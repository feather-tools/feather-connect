"""the POS's answer format, for every answer a program gets from POS 1 (design decision 1).

A success is `{"code": 0, "message": ..., ...}`; a refusal is `{"code": <n>, "message": ...}` with an
HTTP status. The routes raise `PosRefusal` and answer with `refusal.answer()`, and the kit's
common call faults are answered the same way (`COMMON_ANSWERS`, the system's `answers`), so a
program never meets the kit's own `{"detail": ...}`. The token address answers in the POS's accounts format instead
(tokens.py).
"""

import math
from collections.abc import Mapping
from datetime import UTC, datetime, time, timedelta

from fastapi.responses import JSONResponse

from fcon_simulator.kit import Answer

SUCCESS = 0
NOT_AUTHORIZED = 57  # an access token POS 1 does not take
INVALID_VALUE = 1001  # a value of the body or the query POS 1 cannot use
NO_SUCH_ITEM = 1002
NO_SUCH_INVOICE = 1002  # the same code as for an item (design decision 8, open question 9)
MINUTE_LIMIT = 44  # too many calls in a minute: the kit's common call limit
DAY_LIMIT = 45  # too many calls in a day: the POS's own scenario day-limit-reached
NO_SUCH_ORGANIZATION = 6041
REFUSED_CALL = 9403  # made up: POS 1 documents no code for a refused call (design.md, open question 1)
FAILED_CALL = 9500  # made up, likewise for a failed call
MINUTE_LIMIT_RETRY_AFTER_SECONDS = 60


class PosRefusal(Exception):
    """A call POS 1 refuses: its HTTP status, the POS's code and message, and any headers."""

    def __init__(self, status: int, code: int, message: str, headers: Mapping[str, str] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.headers = dict(headers or {})

    def answer(self) -> JSONResponse:
        """The refusal as POS 1 answers it."""
        body = {"code": self.code, "message": self.message}
        return JSONResponse(body, status_code=self.status, headers=self.headers)


def success(message: str, **parts: object) -> dict[str, object]:
    """A successful answer's body: code 0, `message`, and the `parts` the call gives back."""
    return {"code": SUCCESS, "message": message, **parts}


def not_authorized() -> PosRefusal:
    """The refusal of a call whose access token POS 1 does not take (401, code 57)."""
    return PosRefusal(401, NOT_AUTHORIZED, "You are not authorized to perform this operation.")


def no_such_organization() -> PosRefusal:
    """The refusal of a call naming an organization other than POS 1's own (400, code 6041)."""
    return PosRefusal(400, NO_SUCH_ORGANIZATION, "This organization does not exist.")


def invalid(field: str) -> PosRefusal:
    """The refusal of a value POS 1 cannot use, naming its field (400, code 1001)."""
    return PosRefusal(400, INVALID_VALUE, f"{field} is invalid")


def day_limit(now: datetime) -> PosRefusal:
    """The refusal of a call past the daily limit (429, code 45), to try again at the next midnight UTC after `now`."""
    midnight = datetime.combine(now.astimezone(UTC).date() + timedelta(days=1), time(), tzinfo=UTC)
    seconds = math.ceil((midnight - now).total_seconds())
    return PosRefusal(429, DAY_LIMIT, "You have reached the daily limit of API calls.", {"Retry-After": str(seconds)})


def _answer(refusal: PosRefusal) -> Answer:
    """A common scenario's answer: `refusal`, as POS 1 answers it."""
    return refusal.answer


COMMON_ANSWERS: Mapping[str, Answer] = {
    "refused-call": _answer(PosRefusal(403, REFUSED_CALL, "You do not have permission to perform this operation.")),
    "failed-call": _answer(PosRefusal(500, FAILED_CALL, "An internal error occurred. Please try again later.")),
    "call-limit-reached": _answer(
        PosRefusal(
            429,
            MINUTE_LIMIT,
            "You have made too many requests per minute.",
            {"Retry-After": str(MINUTE_LIMIT_RETRY_AFTER_SECONDS)},
        )
    ),
    "sign-in-expired": _answer(not_authorized()),
    "sign-in-refused": _answer(not_authorized()),
}
