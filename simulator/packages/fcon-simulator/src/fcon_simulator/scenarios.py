"""Failure scenarios: the ways a simulated system misbehaves on purpose (design decision 5, R13.4).

The common set every system has, by name, label and answer. A call fault (refused, failed, call
limit, sign-in) has an answer, given in place of the system's own while it is on; the slow and
dropped calls are applied by the call desk (`calls.py`), and the data faults by the system's state
(`state.py`) as it serves entries. A plug-in adds scenarios of its own in the same shape.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from starlette.responses import JSONResponse, Response

type Answer = Callable[[], Response]

REFUSED_CALL = "refused-call"
FAILED_CALL = "failed-call"
SLOW_CALL = "slow-call"
DROPPED_CALL = "dropped-call"
CALL_LIMIT_REACHED = "call-limit-reached"
SIGN_IN_EXPIRED = "sign-in-expired"
SIGN_IN_REFUSED = "sign-in-refused"
DUPLICATES = "duplicates"
LATE_ROWS = "late-rows"
DELETED_FOR_GOOD = "deleted-for-good"
KEYS_REWRITTEN = "keys-rewritten"
FIELD_ADDED = "field-added"
FIELD_REMOVED = "field-removed"
BURST_OF_EVENTS = "burst-of-events"

RETRY_AFTER_SECONDS = 60  # what a call limit tells the caller to wait (design decision 5)


@dataclass(frozen=True)
class Scenario:
    """A failure scenario: its name in the API, its label on the page, how a call is answered while it is on.

    `description` says in a few words what a program meets while it is on (shown under its label).
    Without an `answer`, the scenario changes no answer by itself: the kit's call desk or data
    faults apply it, or a system's own routes ask `state.hits(name)` and act on it (a stale ETag
    on a write, say).
    """

    name: str
    label: str
    answer: Answer | None = None
    description: str = ""


def json_answer(status: int, detail: str, headers: Mapping[str, str] | None = None) -> Answer:
    """An answer of `status` whose JSON body says `detail`, with `headers`."""
    return lambda: JSONResponse({"detail": detail}, status_code=status, headers=headers)


COMMON_SCENARIOS = (
    Scenario(
        REFUSED_CALL,
        "Refused call",
        json_answer(403, "The call was refused."),
        "403, in the system's own error format",
    ),
    Scenario(
        FAILED_CALL,
        "Failed call",
        json_answer(500, "The system failed to answer the call."),
        "500, in the system's own error format",
    ),
    Scenario(SLOW_CALL, "Slow call", description="answered after 5 seconds"),
    Scenario(DROPPED_CALL, "Dropped call", description="the connection is closed partway through the answer"),
    Scenario(
        CALL_LIMIT_REACHED,
        "Call limit reached",
        json_answer(
            429,
            f"Too many calls: try again in {RETRY_AFTER_SECONDS} seconds.",
            {"Retry-After": str(RETRY_AFTER_SECONDS)},
        ),
        f"429, with Retry-After {RETRY_AFTER_SECONDS} seconds",
    ),
    Scenario(
        SIGN_IN_EXPIRED,
        "Sign-in expired",
        json_answer(401, "The sign-in has expired."),
        "401, the sign-in has expired",
    ),
    Scenario(
        SIGN_IN_REFUSED,
        "Sign-in refused",
        json_answer(401, "The sign-in was refused."),
        "401, the sign-in was refused",
    ),
    Scenario(DUPLICATES, "Duplicated entries", description="each entry is served twice"),
    Scenario(LATE_ROWS, "Late rows", description="an entry changed in the last 30 seconds comes later"),
    Scenario(DELETED_FOR_GOOD, "Rows deleted for good", description="a read of changes gets no deletions"),
    Scenario(KEYS_REWRITTEN, "Keys rewritten", description="an automatic change gives an entry a new key"),
    Scenario(FIELD_ADDED, "Field added", description="each entry served carries one more field"),
    Scenario(FIELD_REMOVED, "Field removed", description="each entry served lacks its last field but the key"),
    Scenario(BURST_OF_EVENTS, "Burst of events", description="each automatic round makes 50 changes"),
)
