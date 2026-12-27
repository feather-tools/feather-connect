"""What one read has seen so far, and what follows from it: the records to give, the deletes, the next position.

The pages come in the API's order, so a record may come twice, older, or deleted after it was
given. `Seen` lets no older copy follow a newer one, keeps the deleted ones for the read's end,
since a later page may still give the record again, and says where the next read may start
(design decisions 4 and 7). Pure rules: `reading` calls the API and makes the blocks.
"""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime

from fcon_connector_http.answers import key_in
from fcon_connector_http.changed import ChangedSince, Marked, Moment, is_older, position_at
from fcon_sdk.changes import Fail, Record
from fcon_sdk.values import Position


@dataclass
class Seen:
    """Each key a read has seen, with when its record changed, the deleted ones, and the latest change."""

    key: str
    changed: ChangedSince | None
    mark: Marked | None
    changed_at: dict[str, Moment | None] = field(default_factory=dict[str, Moment | None])
    deleted: dict[str, None] = field(default_factory=dict[str, None])  # its keys, in the order seen
    latest: Moment | None = None
    records: int = 0
    given_deleted_at: Moment | None = None  # the earliest change that deleted a record given before it
    says_when: bool = False  # whether any record had the field its changes are asked by

    def kept(self, records: Iterable[Record]) -> Iterator[Record]:
        """The records to give: not one deleted, nor a copy older than one already given."""
        for record in records:
            self.records += 1
            moment = None if self.changed is None else self.changed.moment_of(record)
            self.says_when = self.says_when or (self.changed is not None and self.changed.is_said_by(record))
            key = key_in(record, self.key)
            if key is None:  # the hub sets it aside
                yield record
                continue
            if is_older(moment, self.changed_at.get(key)):
                continue
            was_given = key in self.changed_at and key not in self.deleted
            if moment is not None or key not in self.changed_at:  # a copy that says no time keeps the one known
                self.changed_at[key] = moment
            if moment is not None and (self.latest is None or is_older(self.latest, moment)):
                self.latest = moment
            if is_marked(self.mark, record):
                self.deleted[key] = None
                if was_given and (self.given_deleted_at is None or is_older(moment, self.given_deleted_at)):
                    self.given_deleted_at = moment
            else:
                self.deleted.pop(key, None)
                yield record

    def not_deleted(self, records: Iterable[Record]) -> tuple[Record, ...]:
        """The records but those found deleted since they were kept."""
        return tuple(record for record in records if key_in(record, self.key) not in self.deleted)

    def refuse_wrong_change_field(self, path: str) -> None:
        """Raises `Fail` when no record had the field its changes are asked by: the next read would ask for everything again."""
        if self.changed is not None and self.records and not self.says_when:
            raise Fail(
                f'no record of {path} has the field "{self.changed.field}", by which its changes are asked for: '
                "check field= of its ChangedSince"
            )

    def position(self, since: Moment | None, began: datetime, of: str) -> Position:
        """Where the read got to; None, which leaves the position, when it saw no change later than it asked for.

        Not past the mark of a record it had given before: the hub deletes only one it held when
        the read began, so the next read must find that mark again.
        """
        reached = self.latest if self.given_deleted_at is None else self.given_deleted_at
        if reached is None or is_older(reached, since):
            return None
        return position_at(reached, began, of)


def is_marked(mark: Marked | None, record: Record) -> bool:
    """Whether the record has the mark of a deleted one."""
    return mark is not None and mark.is_on(record)
