"""Whether a delivery is being tried again, and how far it has got: shown, never stored (#209, point 12b, design decision 4).

A delivery is retrying when it waits or is applying and its last attempt ended `retried`: a passing
error with tries left (`recording.fail`). Its tries are the chargeable attempts since its last move
to waiting, as the ledger counts them; the most it gets is its route's `tries` setting; it next tries
when its open deliver task may run, unknown when it has none (one `fcon data deliver` tries).

`RETRYING` joins these facts onto a query of deliveries `d`, as `rt`, for the pages' queries.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import LiteralString

# The delivery's last attempt, its tries since its last move to waiting, and when its open task may run.
RETRYING: LiteralString = """
    LEFT JOIN LATERAL (
        SELECT d.state IN ('waiting', 'applying') AND last.state = 'retried' AS is_retrying,
            last.error_message AS last_error,
            (SELECT count(*) FROM fcon.delivery_attempt c
                WHERE c.tenant_id = %(tenant_id)s AND c.delivery_id = d.id AND c.is_chargeable
                    AND c.number >= d.tries_from_attempt) AS tries_spent,
            (SELECT min(k.not_before) FROM fcon.task k
                WHERE k.tenant_id = %(tenant_id)s AND k.delivery_id = d.id AND k.state IN ('queued', 'waiting'))
                AS next_try_at
        FROM (SELECT t.state, t.error_message FROM fcon.delivery_attempt t
            WHERE t.tenant_id = %(tenant_id)s AND t.delivery_id = d.id ORDER BY t.number DESC LIMIT 1) last
    ) rt ON true
"""
RETRYING_COLUMNS: LiteralString = " rt.is_retrying, rt.last_error, rt.tries_spent, rt.next_try_at "


@dataclass(frozen=True)
class Retrying:
    """A delivery being tried again: the tries it has spent, the most its route gives, its last error, its next try."""

    tries: int
    of: int
    error: str | None
    next_try_at: datetime | None


@dataclass(frozen=True)
class RetryingFacts:
    """What `RETRYING` read of one delivery; every field None for one never tried."""

    is_retrying: bool | None
    last_error: str | None
    tries_spent: int | None
    next_try_at: datetime | None


def retrying(facts: RetryingFacts, most_tries: int) -> Retrying | None:
    """The delivery's retrying, its route giving it `most_tries`; None for one not being tried again."""
    if not facts.is_retrying:
        return None
    return Retrying(facts.tries_spent or 0, most_tries, facts.last_error, facts.next_try_at)
