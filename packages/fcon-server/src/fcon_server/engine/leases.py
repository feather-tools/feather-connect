"""Renewing a claim's lease (engine-core design decisions 3 and 7): every 10 s by default, by the worker's supervisor (#45).

Fenced by the claim's token, by the database's clock, without an audit record (ADR 0030), and
without a new row version: only the lease's end moves.
"""

from dataclasses import dataclass

from fcon_server.engine.claims import ClaimedTask
from fcon_server.engine.errors import LeaseLostError
from fcon_server.engine.settings import Settings
from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class _Renewed:
    """The renewed task's cancel flag, as the renewal gives it back."""

    is_cancel_requested: bool


# Only the lease's end moves: a renewal, every 10 s, is no edit a person makes, so it leaves the
# row version and who changed the row last as they were, and an operator's cancel at the version
# their page read still applies (convention 13).
_RENEW = """
    UPDATE fcon.task
    SET lease_ends_at = statement_timestamp() + %(lease)s
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND state = 'claimed' AND claim_token = %(claim_token)s
    RETURNING is_cancel_requested
"""


def renew(tx: Transaction, claimed: ClaimedTask, settings: Settings) -> bool:
    """Moves the claim's lease to end `settings.lease` from now; gives whether a cancel was asked for.

    A cancel asked for is the supervisor's cue to end the task as cancelled at its next block
    boundary (#42 round 3).

    Raises `LeaseLostError` when the claim's token is no longer the task's.
    """
    params = {"id": claimed.id, "claim_token": claimed.claim_token, "lease": settings.lease}
    renewed = tx.fetch_one(_Renewed, _RENEW, params)
    if renewed is None:
        raise LeaseLostError
    return renewed.is_cancel_requested


# Read without moving the lease, fenced by the claim's token as the renewal is; the row stays locked, so a
# cancel committed meanwhile is seen, not lost by a park that follows (adversarial round 1).
_CANCEL_REQUESTED = """
    SELECT is_cancel_requested FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND state = 'claimed' AND claim_token = %(claim_token)s
    FOR UPDATE
"""


def is_cancel_requested(tx: Transaction, claimed: ClaimedTask) -> bool:
    """Whether a cancel was asked for the claimed task, as a renewal would give it, leaving the lease as it is.

    Locks the task's row for the rest of the caller's transaction. Raises `LeaseLostError` when the claim's token is no longer the task's.
    """
    found = tx.fetch_one(_Renewed, _CANCEL_REQUESTED, {"id": claimed.id, "claim_token": claimed.claim_token})
    if found is None:
        raise LeaseLostError
    return found.is_cancel_requested


@dataclass(frozen=True)
class _Left:
    """The seconds a claim's lease has left, by the database's clock."""

    seconds: float


# Fenced by the claim's token, as the renewal is; the lease's end and now, both by the database's clock (ADR 0029).
_TIME_LEFT = """
    SELECT extract(epoch FROM lease_ends_at - statement_timestamp())::float AS seconds FROM fcon.task
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND state = 'claimed' AND claim_token = %(claim_token)s
"""


def time_left(tx: Transaction, claimed: ClaimedTask) -> float:
    """The seconds the claim's lease has left, by the database's clock; none once the claim is someone else's (#255)."""
    found = tx.fetch_one(_Left, _TIME_LEFT, {"id": claimed.id, "claim_token": claimed.claim_token})
    return 0.0 if found is None else max(0.0, found.seconds)
