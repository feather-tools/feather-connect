"""What a delivery sent, change by change, as a hold shows what would be (dashboard-pages, #188; spec: approvals).

Each change that was sent is put beside its source's record, as of the delivery's commit, and what
the destination had just before (`sent_before`). What a route sends is made by its transforms, which
may have renamed a personal field, so for one who may not see personal data only the key, what was
done and the outcome are given: no payload is taken from the answers for them.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from uuid import UUID

from fcon_sdk.changes import Op, Record
from fcon_sdk.core.gate import NoRecord
from fcon_server.delivery.kept import KeptChange
from fcon_server.delivery.last_sent import TAKEN, known_record
from fcon_server.delivery.recording import Outcome
from fcon_server.delivery.seen import SeenChange, hidden, seen
from fcon_server.delivery.sent_before import SentAt, records_before, slice_before
from fcon_server.delivery.sources import SliceOf, review_of, sources_of
from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class KeptAnswer:
    """A row of a delivery's answers: the change, what was answered, and when. `payload` is None when it was not asked for."""

    change_id: str
    key: str
    sent_key: str | None
    op: Op
    outcome: Outcome
    destination_id: str | None
    reason: str | None
    at: datetime
    payload: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class _Of:
    """What the delivery is of: its route, its slice and its commit, and whether it replaced the slice."""

    route_id: UUID
    dataset_id: UUID
    partition_id: UUID
    commit_number: int
    replaces_slices: bool


_OF = """
    SELECT d.route_id, d.dataset_id, d.partition_id, d.commit_number,
        coalesce(c.definition ->> 'write_mode' = 'replace_slice', false) AS replaces_slices
    FROM fcon.delivery d
    JOIN fcon.catalog_entry e ON e.tenant_id = %(tenant_id)s AND e.id = d.route_id
    LEFT JOIN fcon.catalog_definition c ON c.tenant_id = %(tenant_id)s
        AND c.package_version_id = e.package_version_id AND c.entry_id = e.id
    WHERE d.tenant_id = %(tenant_id)s AND d.id = %(id)s
"""


def changes_sent(
    tx: Transaction, delivery_id: UUID, answers: Sequence[KeptAnswer], *, may_see: bool
) -> tuple[SeenChange, ...]:
    """The changes these answers of the delivery are of, in their order; one the destination skips was never sent.

    `may_see` says whether the caller may see personal data; without it no value is given.
    """
    of = tx.fetch_one(_Of, _OF, {"id": delivery_id})
    sent = [each for each in answers if each.outcome != "skipped"]
    if of is None or not sent:
        return ()
    before = _before(tx, delivery_id, of, sent)
    changes = [_kept(each, of, before[each.change_id], may_see=may_see) for each in sent]
    if may_see:
        review = review_of(tx, of.route_id)
        sources = sources_of(tx, SliceOf(of.dataset_id, of.partition_id), changes)
        shown = [seen(change, source, review, 0) for change, source in zip(changes, sources, strict=True)]
    else:
        shown = [hidden(change, 0) for change in changes]
    return tuple(replace(line, why=_not_taken(each)) for line, each in zip(shown, sent, strict=True))


def _before(tx: Transaction, delivery_id: UUID, of: _Of, sent: Sequence[KeptAnswer]) -> dict[str, Record | NoRecord]:
    """What the destination had of each change's record before the delivery."""
    if not of.replaces_slices:
        places = {each.change_id: SentAt(delivery_id, of.partition_id, each.at) for each in sent}
        return records_before(tx, of.route_id, places)
    was = slice_before(tx, of.route_id, of.partition_id, min(each.at for each in sent))
    if was is None:
        return {each.change_id: NoRecord.NOT_KNOWN for each in sent}
    return {
        each.change_id: was[each.change_id].record if each.change_id in was else NoRecord.NOT_THERE for each in sent
    }


def _kept(answer: KeptAnswer, of: _Of, before: Record | NoRecord, *, may_see: bool) -> KeptChange:
    """The change as the gate keeps one, so that it is shown the same; without its values when they may not be seen."""
    is_known = before is not NoRecord.NOT_KNOWN
    current = None if isinstance(before, NoRecord) else before if may_see else dict[str, object]()
    return KeptChange(
        answer.change_id,
        answer.key,
        answer.op,
        answer.sent_key or answer.key,
        None if answer.op == "delete" or answer.payload is None else known_record(answer.payload),
        of.commit_number,
        0,
        0,
        current=current,
        known_from="last sent" if is_known else "not known",
    )


def _not_taken(answer: KeptAnswer) -> str | None:
    """Why the destination did not take the change; None when it did."""
    if answer.outcome in TAKEN:
        return None
    return answer.outcome if answer.reason is None else f"{answer.outcome}: {answer.reason}"
