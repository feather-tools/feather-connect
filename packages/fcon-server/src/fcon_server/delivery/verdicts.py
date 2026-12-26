"""What judging a delivery decided, kept on its row, and whether an approver let it go (approval-gate, decisions 2 and 3).

A delivery judged as a whole keeps its verdict with the fingerprint of the policy it was judged
under, so a resumed attempt judges it again only when the policy changed since. Its row also counts
how many of its changes each rule matched, held or only watched. A delivery an approver let go
sends what was kept and is never judged again (`approval_of`). All of it is audited with the row,
so none of it holds a record's key or value. Read by `gate`, `sending` and `holding`.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, cast
from uuid import UUID

from psycopg.types.json import Jsonb

from fcon_sdk.core.gate_judging import Verdict
from fcon_server.delivery.ledger import Delivery
from fcon_server.store.tables import DELIVERY
from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class KeptVerdict:
    """A delivery's verdict, the fingerprint of the policy it was judged under, and each block's shaped digest.

    `shaped` is what the route's transforms made of each block as it was judged, by the block's
    number, so a later attempt that shapes a block otherwise is told (adversarial review, round 1).
    """

    verdict: Verdict
    policy: str
    shaped: Mapping[int, str] = field(default_factory=dict[int, str])

    def as_values(self) -> dict[str, object]:
        """The delivery's columns that keep it."""
        shaped = {str(number): digest for number, digest in self.shaped.items()}
        return {"verdict": Jsonb({**self.verdict.as_json(), "shaped": shaped}), "verdict_policy": self.policy}


@dataclass(frozen=True)
class _Row:
    """What a delivery keeps of its judging, and its row version."""

    verdict: dict[str, Any] | None
    verdict_policy: str | None
    matched_by_rule: dict[str, int]
    row_version: int


_ROW = """
    SELECT verdict, verdict_policy, matched_by_rule, row_version FROM fcon.delivery
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s
"""


def _row(tx: Transaction, delivery_id: UUID) -> _Row:
    """The delivery's judging as it stands."""
    found = tx.fetch_one(_Row, _ROW, {"id": delivery_id})
    if found is None:  # pragma: no cover - the caller read the delivery in this transaction
        raise LookupError(delivery_id)
    return found


def kept_verdict(tx: Transaction, delivery_id: UUID) -> KeptVerdict | None:
    """What judging the whole delivery decided; None when it never was."""
    row = _row(tx, delivery_id)
    if row.verdict is None or row.verdict_policy is None:
        return None
    shaped = cast(dict[str, str], row.verdict.get("shaped", {}))
    return KeptVerdict(
        Verdict.from_json(row.verdict), row.verdict_policy, {int(number): each for number, each in shaped.items()}
    )


def keep_verdict(tx: Transaction, delivery_id: UUID, judged: KeptVerdict) -> None:
    """Keeps the verdict on the delivery, in the place of an earlier one."""
    tx.update(DELIVERY, {"id": delivery_id}, judged.as_values(), _row(tx, delivery_id).row_version)


def matched_with(tx: Transaction, delivery_id: UUID, matched: Mapping[str, int]) -> dict[str, int]:
    """The delivery's counts by rule with these added."""
    counts = dict(_row(tx, delivery_id).matched_by_rule)
    for rule, count in matched.items():
        counts[rule] = counts.get(rule, 0) + count
    return counts


def add_matched(tx: Transaction, delivery_id: UUID, matched: Mapping[str, int]) -> None:
    """Adds how many more of the delivery's changes each rule matched to its counts."""
    if matched:
        values = {"matched_by_rule": Jsonb(matched_with(tx, delivery_id, matched))}
        tx.update(DELIVERY, {"id": delivery_id}, values, _row(tx, delivery_id).row_version)


type Approval = Literal["none", "as kept", "not seen"]
"""What an approver let go of a delivery: nothing yet; what was kept of it; or, before the approval gate, the
delivery with nothing kept to look at."""


@dataclass(frozen=True)
class _Id:
    """A row's id."""

    id: UUID


_APPROVED = """
    SELECT id FROM fcon.hold
    WHERE tenant_id = %(tenant_id)s AND delivery_id = %(delivery_id)s AND kind = 'delivery' AND state = 'approved'
    LIMIT 1
"""


def approval_of(tx: Transaction, delivery: Delivery) -> Approval:
    """What an approver let go of the delivery, waited for as a whole.

    One approved with nothing kept, held by a version before the gate, is to be held once more, now
    with its changes to see (design decision 3).
    """
    if tx.fetch_one(_Id, _APPROVED, {"delivery_id": delivery.id}) is None:
        return "none"
    judged = kept_verdict(tx, delivery.id)
    return "as kept" if judged is not None and judged.verdict.is_whole else "not seen"
