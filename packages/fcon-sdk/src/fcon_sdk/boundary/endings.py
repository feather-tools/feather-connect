"""How a package's error ends what it stopped, as the host tells the supervisor: for now (passing), for good (lasting), or waiting for a budget.

Shared by the host's tasks (`host.py`) and an event seal's failing fetch batches (`event_reads.py`).
"""

import traceback

from fcon_sdk.boundary.crossing import RecordFailed
from fcon_sdk.boundary.signing_in import TokenRejected
from fcon_sdk.boundary.web import BudgetStop, BudgetWait
from fcon_sdk.changes import Fail, Retry
from fcon_sdk.engine.delivering import PROGRAMMING_ERRORS
from fcon_sdk.errors import FlowCodeError


def ended(err: Exception | BudgetStop, asked: str) -> dict[str, object]:
    """How what its package's error stopped ended, as the `end` frame's fields.

    `Retry` is passing with its wait (`asked` its reason when it gives none); `Fail` (naming the
    record's key for a `RecordFailed`), a package
    that cannot be used and a programming error are lasting; a signed-in call's token turned
    down is `token_rejected` (oauth2-tokens, design decision 7); a budget's wait is `waiting`
    and its never lasting (`_budget_ended`); any other error is passing (#49
    round 2 fix 1). A traceback is the reason of the last two.
    """
    if isinstance(err, BudgetStop):
        return _budget_ended(err)
    if isinstance(err, TokenRejected):
        return {"outcome": "token_rejected", "reason": str(err)}
    if isinstance(err, Retry):
        wait = None if err.after is None else err.after.total_seconds()
        return {"outcome": "passing", "reason": err.reason or asked, "retry_after_s": wait}
    if isinstance(err, RecordFailed):
        return {"outcome": "lasting", "reason": err.reason, "key": err.key}
    if isinstance(err, Fail):
        return {"outcome": "lasting", "reason": err.reason}
    if isinstance(err, FlowCodeError):
        return {"outcome": "lasting", "reason": f"{err.code}: {err}"}
    traceback_text = "".join(traceback.format_exception(err)).strip()
    return {"outcome": "lasting" if isinstance(err, PROGRAMMING_ERRORS) else "passing", "reason": traceback_text}


def _budget_ended(stop: BudgetStop) -> dict[str, object]:
    """How a budget's stop ended what it stopped: `waiting` for the budget until its time, or lasting with the never's reason.

    Neither is a crash of the package's: the supervisor parks a waiting task, spending no try
    (call-budgets, design decision 6).
    """
    if isinstance(stop, BudgetWait):
        return {"outcome": "waiting", "budget": stop.budget, "until": stop.until.isoformat()}
    return {"outcome": "lasting", "reason": str(stop)}
