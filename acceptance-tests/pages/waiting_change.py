"""One change of a hold, as `fcon holds show <hold> --json` answers it (approval-gate, design decision 9).

The answer is {"hold": {..., "behind", "changes": [...]}}, one entry for every change still waiting. An
approver who may not see personal data gets no "record" or "current", and as "why" the rule's own text,
without values. What each field holds is said beside it below; pages/approvals.py asks for the hold and compares what it finds.
"""

from dataclasses import dataclass
from decimal import Decimal

from pages.price_project import PRICE

DELETE = "delete"
LAST_SENT = "last sent"  # what `current` is when the destination can't be read: the last value the route sent


@dataclass(frozen=True)
class WaitingChange:
    """One change of a hold; what the answer leaves out is None."""

    key: str  # the record's key
    op: str  # "upsert" or "delete"
    rule: str | None  # the name of the rule that holds it
    why: str | None  # why it waits, in the spec's words, with the values that matched
    record: dict | None  # what would be sent; nothing for a delete
    current: dict | None  # what the destination has now, as far as the hub knows
    current_is: str | None  # how that is known: "read", "last sent" or "not known"
    behind: int | None  # how many later changes of the record wait behind it, every one counted

    @classmethod
    def shown(cls, entry):
        """The change of one entry of the hold's "changes"."""
        others = {name: entry.get(name) for name in ("rule", "why", "record", "current", "current_is", "behind")}
        return cls(str(entry["key"]), entry["op"], **others)

    @staticmethod
    def _price(record):
        return None if record is None or record.get(PRICE) is None else Decimal(str(record[PRICE]))

    def price_if_approved(self):
        """The price that would be sent, or None."""
        return self._price(self.record)

    def price_now(self):
        """The price the destination has now, or None."""
        return self._price(self.current)


def changes_in(hold):
    """The changes of a hold as `fcon holds show` answered it."""
    return [WaitingChange.shown(entry) for entry in hold["changes"]]
