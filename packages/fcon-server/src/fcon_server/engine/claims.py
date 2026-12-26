"""Claiming a task (engine-core design decisions 2, 6 and 7): one statement, across tenants, fair between flows.

Of one flow's waiting work, what a person or an event started goes first, with a place kept for it, and
the rest gets its turn (ADR 0056).

A worker's supervisor (#45) claims; the claim gives the task with its tenant, and every later
statement for it runs in a context built from that tenant.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID

from fcon_server.engine import ENGINE
from fcon_server.engine.settings import Settings
from fcon_server.engine.triggers import URGENT, Trigger
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Transaction

TURN_AFTER = timedelta(minutes=1)  # how long a trigger goes without a claim before its turn (ADR 0056)


@dataclass(frozen=True)
class ClaimedTask:
    """A task as its claim gives it: whose it is, what to do, and the token that fences each write of this claim.

    `tries_spent` is the tries its earlier attempts spent; `claimed_at`, by the database's clock,
    is when this attempt started.
    """

    tenant_id: str
    id: UUID
    kind: str
    run_id: UUID | None
    flow_id: UUID
    package_version: str
    partition_id: UUID | None
    delivery_id: UUID | None
    interval_at: datetime | None
    claim_token: UUID = field(repr=False)  # never in a log line or an error message (design § Threats)
    claim_count: int
    tries_spent: int
    lease_ends_at: datetime
    claimed_at: datetime
    trigger: Trigger = "poll"  # what started its work (ADR 0056)
    is_hosted: bool = False  # a seal of a pushed slice, run in its package's host (events-and-readiness, decision 3)


def claim(  # noqa: PLR0913  # the transaction and settings, and what the worker may take
    tx: Transaction,
    settings: Settings,
    hosted: Sequence[tuple[str, str]] | None = None,
    kinds: Sequence[str] | None = None,
    hosted_tenant: str | None = None,
    *,
    only_urgent: bool = False,
) -> ClaimedTask | None:
    """Claims the next task any tenant has to do, or gives None when there is none.

    Fair between flows (design decision 6): each flow's oldest task in turn, high priority first,
    none of a flow with `settings.cap_per_flow` tasks claimed. The claim gets a new token and a
    lease of `settings.lease` from the database's clock. A worker gives the (package, version)
    pairs it `hosted`, so it claims read and deliver tasks only of those (engine-workers, design
    decision 5), and plan and seal tasks whatever it hosts (engine-tasks, decision 1), but for a
    hosted seal task, taken as a read task is (events-and-readiness, decision 3); and the `kinds`
    it runs. With `hosted_tenant`, the hosted versions are that tenant's only (package-switch,
    decision 2).

    Of one flow's tasks, those a person started go first, then an event's, then the poll's, then the
    comparison's; but once a minute, a trigger with a task that waited so long gets a turn before
    them, the trigger claimed longest ago first when two are due. The last two take all but one of
    the flow's places. With `only_urgent`, the first two are claimed alone, for a worker's last free
    place (ADR 0056).
    """
    params = {
        "packages": None if hosted is None else [package for package, _ in hosted],
        "versions": None if hosted is None else [version for _, version in hosted],
        "kinds": None if kinds is None else list(kinds),
        "hosted_tenant": hosted_tenant,
        "claim_token": new_id(),
        "lease": settings.lease,
        "cap_per_flow": settings.cap_per_flow,
        "urgent": list(URGENT),
        "only_urgent": only_urgent,
        "turn_after": TURN_AFTER,
        "now": tx.now(),
        "engine": ENGINE,
    }
    claimed = tx.fetch_across_tenants(ClaimedTask, "claim", params)
    return claimed[0] if claimed else None
