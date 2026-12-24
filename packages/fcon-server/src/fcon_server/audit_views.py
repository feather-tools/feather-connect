"""What the audit log's pages print: who did what to which item, newest first, and one record field by field.

The address holds what the list is narrowed to, so it can be shared (dashboard-pages, design
decision 5). An unknown choice in it narrows nothing.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID

from fcon_server.run_views import (
    ADMINISTRATION_TABS,
    AUDIT_PATH,
    BEFORE_FIELD,
    USERS_PATH,
    Choice,
    Fact,
    Fields,
    Link,
    Shell,
    Who,
    address,
    shell,
    when,
)
from fcon_server.user_views import ADMINISTRATION
from fcon_server.users.audit_log import (
    ACTIONS,
    EVERYONE,
    KINDS,
    PEOPLE,
    SYSTEM,
    AuditFilter,
    AuditLine,
    AuditPage,
    AuditRecord,
)

AUDIT_LOG = Link("Audit log", AUDIT_PATH)
BY_FIELD, NAME_FIELD, ACTION_FIELD, KIND_FIELD, ITEM_FIELD = "by", "name", "action", "kind", "item"
WHO = {
    PEOPLE: "people and tokens",
    SYSTEM: "the system and commands",
    EVERYONE: "everyone",
}
NONE = "–"  # a field the item did not have, or has no longer


def record_path(record: UUID) -> str:
    """One record's page."""
    return f"{AUDIT_PATH}/{record}"


def filter_fields(narrowed: AuditFilter) -> Fields:
    """What the list is narrowed to, as its address says it; the default is left out."""
    return (
        (BY_FIELD, "" if narrowed.by == PEOPLE else narrowed.by),
        (NAME_FIELD, narrowed.name),
        (ACTION_FIELD, narrowed.action or ""),
        (KIND_FIELD, narrowed.kind or ""),
        (ITEM_FIELD, narrowed.item),
    )


@dataclass(frozen=True)
class RecordLine:
    """A record as the list shows it, and its page."""

    at: str
    who: str
    did: str
    item: str
    reason: str
    href: str


@dataclass(frozen=True)
class AuditView:
    """The Audit log page: a page of records, and what they are narrowed to."""

    shell: Shell
    lines: tuple[RecordLine, ...]
    by: tuple[Choice, ...]
    name: str
    actions: tuple[Choice, ...]
    kinds: tuple[Choice, ...]
    item: str
    older: Link | None
    newest: Link | None
    empty: str = "No record matches."


def _choices(known: Iterable[str], chosen: str | None) -> tuple[Choice, ...]:
    """Any, then each known choice, the chosen one marked."""
    return (Choice("", "any", chosen is None), *(Choice(each, each, each == chosen) for each in known))


def _record_line(line: AuditLine) -> RecordLine:
    """A record's row."""
    return RecordLine(when(line.at), line.who, line.did, line.item, line.reason or "", record_path(line.id))


def audit_view(who: Who, page: AuditPage, narrowed: AuditFilter, before: UUID | None) -> AuditView:
    """The page of records older than `before`, so narrowed."""
    fields = filter_fields(narrowed)
    started = "" if before is None else str(before)
    return AuditView(
        shell(
            who,
            current=USERS_PATH,
            heading="Audit log",
            path=AUDIT_PATH,
            crumbs=(ADMINISTRATION, AUDIT_LOG),
            fields=(*fields, (BEFORE_FIELD, started)),
            tabs=ADMINISTRATION_TABS,
        ),
        tuple(_record_line(line) for line in page.lines),
        tuple(Choice(value, text, value == narrowed.by) for value, text in WHO.items()),
        narrowed.name,
        _choices(ACTIONS, narrowed.action),
        _choices(KINDS, narrowed.kind),
        narrowed.item,
        None
        if page.next_before is None
        else Link("Older records", address(AUDIT_PATH, (*fields, (BEFORE_FIELD, str(page.next_before))))),
        None if before is None else Link("Newest records", address(AUDIT_PATH, fields)),
    )


@dataclass(frozen=True)
class FieldLine:
    """A field of the item, before and after."""

    name: str
    before: str
    after: str


@dataclass(frozen=True)
class RecordView:
    """One record's page: who did what, when and why, and each field it changed."""

    shell: Shell
    facts: tuple[Fact, ...]
    fields: tuple[FieldLine, ...]
    same_item: Link
    no_fields: str


def _no_fields(did: str) -> str:
    """The line in place of the fields when a record has none."""
    return "Nothing was changed: the change was refused." if did == "refused" else "No field of it is kept."


def record_view(who: Who, record: AuditRecord) -> RecordView:
    """The page of one record."""
    line, path = record.line, record_path(record.line.id)
    facts = (
        Fact("When", when(line.at)),
        Fact("Who", line.who),
        Fact("Did", line.did),
        Fact("Item", line.item),
        Fact("Reason", line.reason or NONE),
        Fact("Request", record.request_id),
    )
    return RecordView(
        shell(
            who,
            current=USERS_PATH,
            heading=f"{line.item}, {line.did}",
            path=path,
            crumbs=(ADMINISTRATION, AUDIT_LOG, Link("Record", path)),
        ),
        facts,
        tuple(
            FieldLine(
                field.name.replace("_", " "),
                NONE if field.before is None else field.before,
                NONE if field.after is None else field.after,
            )
            for field in record.fields
        ),
        Link("Everything done to it", address(AUDIT_PATH, ((BY_FIELD, EVERYONE), (ITEM_FIELD, record.row_key)))),
        _no_fields(line.did),
    )
