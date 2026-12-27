"""The audit log, read for an administrator (dashboard-pages, design decision 5): who did what to which item, and when.

The store writes a record with every change and every refusal (`fcon_server.store.transaction`);
nothing here writes one. The list is newest first, by the record's id, which carries its time, 25
a page, and narrowed by who, action, kind and item. Records that only note a use, a session's last
request or a token's, are left out. An item is named as people name it: a user, token, flow or
package by its name, looked up now, so a renamed one reads as it is called today.

A secret's value is never in the log; a column that holds one is not shown even if a record had it.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import LiteralString, TypeGuard
from uuid import UUID

from fcon_server.data.masking import HIDDEN, personal_of
from fcon_server.store.errors import NotFoundError
from fcon_server.store.tables import TABLES
from fcon_server.store.transaction import SECRET, Store, Transaction
from fcon_server.users.names import names_of
from fcon_server.users.rights import Action, Caller, require
from fcon_server.users.rules import normal_name

PAGE = 25  # records a page shows
LONGEST_VALUE = 1000  # characters of a field's value a page shows
LONGEST_ITEM = 200  # characters of an item's name the list shows
PEOPLE, EVERYONE, SYSTEM = "people", "everyone", "system"  # who the list may be narrowed to, besides one name

# What was done, as the page says it and as the log keeps it.
ACTIONS: Mapping[str, str] = {"added": "insert", "changed": "update", "removed": "delete", "refused": "refused"}
_DONE = {kept: said for said, kept in ACTIONS.items()}


@dataclass(frozen=True)
class _Kind:
    """How a table's rows are named: a word, the columns that hold the row's own name, and the one it is part of.

    A row with no name of its own is named by its id, unless `without_id`: the word, and what the row
    is part of, say it all.
    """

    word: str
    own: tuple[str, ...] = ()
    of: str | None = None
    of_word: str = ""
    without_id: bool = False


_KINDS: Mapping[str, _Kind] = {
    "fcon.user": _Kind("user", ("name",)),
    "fcon.session": _Kind("sign-in", of="user_id", without_id=True),
    "fcon.sign_in_attempt": _Kind("sign-in attempt", ("name",)),
    "fcon.api_token": _Kind("API token", ("name",)),
    "fcon.tenant": _Kind("permission", without_id=True),
    "fcon.catalog_entry": _Kind("", ("kind", "name")),
    "fcon.catalog_definition": _Kind("definition", of="entry_id", without_id=True),
    "fcon.package_version": _Kind("package version", ("version",), of="package"),
    "fcon.operator_setting": _Kind("setting", ("setting",), of="entry_id"),
    "fcon.connection_setting": _Kind("setting", ("setting",), of="connection", of_word="connection "),
    "fcon.connection_secret": _Kind("secret", ("secret",), of="connection", of_word="connection "),
    "fcon.encryption_key": _Kind("key secrets are encrypted with", without_id=True),
    "fcon.package": _Kind("package", ("name",)),
    "fcon.published_version": _Kind("package version", ("version",), of="package_id"),
    "fcon.package_state": _Kind("package in use", of="package_id", without_id=True),
    "fcon.package_index": _Kind("package index", ("url",)),
    "fcon.registry_limit": _Kind("registry limits", without_id=True),
    "fcon.budget": _Kind("budget", ("name",)),
    "fcon.run": _Kind("run", of="flow_id"),
    "fcon.delivery": _Kind("delivery", of="route_id"),
    "fcon.set_aside_record": _Kind("set-aside record", of="route_id"),
    "fcon.hold": _Kind("hold", of="route_id"),
    "fcon.readiness_period": _Kind("period", of="flow_id"),
}
_NAMING = sorted({column for kind in _KINDS.values() for column in (*kind.own, kind.of) if column is not None})

# The kinds the list may be narrowed to, each with the tables it stands for.
KINDS: Mapping[str, tuple[str, ...]] = {
    "user": ("fcon.user",),
    "sign-in": ("fcon.session", "fcon.sign_in_attempt"),
    "API token": ("fcon.api_token",),
    "permission": ("fcon.tenant",),
    "flow, dataset or route": ("fcon.catalog_entry",),
    "setting": ("fcon.operator_setting",),
    "connection": ("fcon.connection_setting", "fcon.connection_secret"),
    "encryption key": ("fcon.encryption_key",),
    "package": ("fcon.package", "fcon.published_version", "fcon.package_state"),
    "registry": ("fcon.package_index", "fcon.registry_limit"),
    "budget": ("fcon.budget",),
    "run": ("fcon.run",),
    "delivery": ("fcon.delivery",),
    "set-aside record": ("fcon.set_aside_record",),
    "hold": ("fcon.hold",),
    "period": ("fcon.readiness_period",),
}
_SECRETS: Mapping[str, frozenset[str]] = {table.name: table.secret for table in TABLES}
# What every row has and the store fills: the record's own head says who and when.
_FILLED = ("tenant_id", "created_at", "created_by", "updated_at", "updated_by", "row_version")


@dataclass(frozen=True)
class AuditFilter:
    """What the log is narrowed to: who, or one `name` in its place; an action, a kind and an item, "" or None for any."""

    by: str = PEOPLE
    name: str = ""
    action: str | None = None
    kind: str | None = None
    item: str = ""


@dataclass(frozen=True)
class AuditLine:
    """One record as the list shows it: who did what to which item, when, and the reason given or the refusal's."""

    id: UUID
    at: datetime
    who: str
    did: str
    item: str
    reason: str | None


@dataclass(frozen=True)
class AuditPage:
    """A page of the log, newest first, and the id the older page starts before; None when there is none."""

    lines: tuple[AuditLine, ...]
    next_before: UUID | None


@dataclass(frozen=True)
class AuditField:
    """A field of the item before and after, None for none; a long value cut."""

    name: str
    before: str | None
    after: str | None


@dataclass(frozen=True)
class AuditRecord:
    """One record: its line, the item's id, the request it was made in, and the fields it changed, or all of a new or removed item."""

    line: AuditLine
    row_key: str
    request_id: str
    fields: tuple[AuditField, ...]


@dataclass(frozen=True)
class _Record:
    """A record as read, with the item's few columns that name it."""

    id: UUID
    created_at: datetime
    created_by: str
    request_id: str
    table_name: str
    action: str
    row_key: str
    reason: str | None
    naming: dict[str, str | None] | None


_RECORDS: LiteralString = """
    SELECT a.id, a.created_at, a.created_by, a.request_id, a.table_name, a.action, a.row_key, a.reason,
        (SELECT jsonb_object_agg(f.key, f.value) FROM jsonb_each_text(coalesce(a.after, a.before)) AS f
         WHERE f.key = ANY(%(naming)s::text[])) AS naming
    FROM fcon.audit a
    WHERE a.tenant_id = %(tenant_id)s
"""
# A session's last request and a token's last use: what a record holds besides them is no change.
_NOT_ONLY_A_USE: LiteralString = """
    AND NOT (a.action = 'update' AND a.table_name IN ('fcon.session', 'fcon.api_token')
        AND a.before - ARRAY['last_seen_at', 'last_used_at', 'updated_at', 'updated_by', 'row_version']
          = a.after - ARRAY['last_seen_at', 'last_used_at', 'updated_at', 'updated_by', 'row_version'])
"""
_NEWEST: LiteralString = " ORDER BY a.id DESC LIMIT %(limit)s"
_BY: Mapping[str, LiteralString] = {
    PEOPLE: " AND a.created_by NOT LIKE 'system:%%'",
    SYSTEM: " AND a.created_by LIKE 'system:%%'",
    EVERYONE: "",
}
# The actors a typed name stands for besides one as the log keeps it: a user, a token.
_ACTORS = """
    SELECT 'user:' || u.id AS actor FROM fcon.user u WHERE u.tenant_id = %(tenant_id)s AND u.name = %(user)s
    UNION ALL SELECT 'token:' || t.id FROM fcon.api_token t WHERE t.tenant_id = %(tenant_id)s AND t.name = %(name)s
"""
# The actors are looked up first and given as values, so that the index by actor is used, however long the log.
_BY_ACTORS: LiteralString = " AND a.created_by = ANY(%(actors)s::text[])"
# The rows an item's typed name or id stands for, in each table: found among the rows of today, and, for
# those that can be removed, among the log's own records of them. A refused change of a setting or a
# version is kept under "name/setting" or "name/version": '0' is the character after '/'.
_ITEM: LiteralString = """
    AND (a.table_name, a.row_key) IN (
        SELECT known.name, %(item)s FROM unnest(%(tables)s::text[]) AS known (name)
        UNION ALL SELECT 'fcon.user', u.id::text FROM fcon.user u
            WHERE u.tenant_id = %(tenant_id)s AND u.name = %(user_item)s
        UNION ALL SELECT 'fcon.api_token', t.id::text FROM fcon.api_token t
            WHERE t.tenant_id = %(tenant_id)s AND t.name = %(item)s
        UNION ALL SELECT 'fcon.catalog_entry', e.id::text FROM fcon.catalog_entry e
            WHERE e.tenant_id = %(tenant_id)s AND e.name = %(item)s
        UNION ALL SELECT 'fcon.operator_setting', s.id::text FROM fcon.operator_setting s
            JOIN fcon.catalog_entry e ON e.tenant_id = s.tenant_id AND e.id = s.entry_id
            WHERE s.tenant_id = %(tenant_id)s AND e.tenant_id = %(tenant_id)s AND e.name = %(item)s
        UNION ALL SELECT owned.name, owned.id::text FROM (
            SELECT 'fcon.package' AS name, p.id, p.name AS package FROM fcon.package p
            WHERE p.tenant_id = %(tenant_id)s
            UNION ALL SELECT 'fcon.published_version', v.id, p.name FROM fcon.published_version v
            JOIN fcon.package p ON p.tenant_id = v.tenant_id AND p.id = v.package_id
            WHERE v.tenant_id = %(tenant_id)s AND p.tenant_id = %(tenant_id)s
            UNION ALL SELECT 'fcon.package_state', i.id, p.name FROM fcon.package_state i
            JOIN fcon.package p ON p.tenant_id = i.tenant_id AND p.id = i.package_id
            WHERE i.tenant_id = %(tenant_id)s AND p.tenant_id = %(tenant_id)s) AS owned
            WHERE owned.package = %(item)s
        UNION ALL SELECT r.table_name, r.row_key FROM fcon.audit r
            WHERE r.tenant_id = %(tenant_id)s
              AND r.table_name IN ('fcon.connection_setting', 'fcon.connection_secret', 'fcon.package_index', 'fcon.budget')
              AND %(item)s IN (coalesce(r.after, r.before) ->> 'connection', coalesce(r.after, r.before) ->> 'url',
                  coalesce(r.after, r.before) ->> 'name')
        UNION ALL SELECT r.table_name, r.row_key FROM fcon.audit r
            WHERE r.tenant_id = %(tenant_id)s
              AND r.table_name IN ('fcon.operator_setting', 'fcon.connection_setting', 'fcon.connection_secret',
                  'fcon.published_version')
              AND r.row_key > %(item)s || '/' AND r.row_key < %(item)s || '0')
"""


@dataclass(frozen=True)
class _Named:
    """An id and the name its item goes by."""

    id: str
    name: str


_ITEM_NAMES = """
    SELECT u.id::text AS id, u.name FROM fcon.user u
    WHERE u.tenant_id = %(tenant_id)s AND u.id = ANY(%(ids)s::uuid[])
    UNION ALL SELECT t.id::text, t.name FROM fcon.api_token t
    WHERE t.tenant_id = %(tenant_id)s AND t.id = ANY(%(ids)s::uuid[])
    UNION ALL SELECT e.id::text, e.kind || ' ' || e.name FROM fcon.catalog_entry e
    WHERE e.tenant_id = %(tenant_id)s AND e.id = ANY(%(ids)s::uuid[])
    UNION ALL SELECT p.id::text, p.name FROM fcon.package p
    WHERE p.tenant_id = %(tenant_id)s AND p.id = ANY(%(ids)s::uuid[])
"""


def audit_page(store: Store, caller: Caller, narrowed: AuditFilter, before: UUID | None = None) -> AuditPage:
    """The page of the log older than the record `before` (else the newest), for an administrator."""
    require(store, caller, Action.SEE_AUDIT_LOG)
    query, params = _narrowed(narrowed)
    if before is not None:
        query += " AND a.id < %(before)s"
    with store.transaction(caller.context) as tx:
        if narrowed.name.strip():
            params["actors"] = _actors(tx, narrowed.name.strip())
        params |= {"before": before, "naming": _NAMING, "limit": PAGE + 1}
        found = tx.fetch_all(_Record, query + _NEWEST, params)
        lines = _lines(tx, found[:PAGE])
    return AuditPage(lines, lines[-1].id if len(found) > PAGE else None)


@dataclass(frozen=True)
class _Actor:
    """An actor, as the log keeps it."""

    actor: str


def _actors(tx: Transaction, name: str) -> list[str]:
    """The actors the typed `name` stands for: a user's, a token's, and itself."""
    return [name, *(row.actor for row in tx.fetch_all(_Actor, _ACTORS, {"name": name, "user": normal_name(name)}))]


def _narrowed(narrowed: AuditFilter) -> tuple[LiteralString, dict[str, object]]:
    """The records narrowed so, without the records that only note a use: the query and its values, but for `actors`."""
    query = _RECORDS + _NOT_ONLY_A_USE
    item = narrowed.item.strip()
    params: dict[str, object] = {}
    query += _BY_ACTORS if narrowed.name.strip() else _BY[narrowed.by]
    if narrowed.action is not None:
        query += " AND a.action = %(action)s"
        params["action"] = ACTIONS[narrowed.action]
    if narrowed.kind is not None:
        query += " AND a.table_name = ANY(%(kind)s::text[])"
        params["kind"] = list(KINDS[narrowed.kind])
    if item:
        query += _ITEM
        params |= {"item": item, "user_item": normal_name(item), "tables": [table.name for table in TABLES]}
    return query, params


def _lines(tx: Transaction, records: Collection[_Record]) -> tuple[AuditLine, ...]:
    """The records as the list shows them, who and what looked up by name."""
    who = names_of(tx, [record.created_by for record in records])
    ids = {text for record in records for text in (record.row_key, *(record.naming or {}).values()) if _is_id(text)}
    names = {row.id: row.name for row in tx.fetch_all(_Named, _ITEM_NAMES, {"ids": sorted(ids)})}
    return tuple(
        AuditLine(
            record.id,
            record.created_at,
            who[record.created_by],
            _DONE[record.action],
            _item(record, names),
            record.reason,
        )
        for record in records
    )


def _is_id(text: str | None) -> TypeGuard[str]:
    """Whether a value is an id, such as the user a session belongs to."""
    try:
        return text is not None and str(UUID(text)) == text
    except ValueError:
        return False


def _item(record: _Record, names: Mapping[str, str]) -> str:
    """The record's item as people name it: "setting schedule of flow shop.daily", or its kind and id."""
    kind = _KINDS.get(record.table_name, _Kind(record.table_name.removeprefix("fcon.").replace("_", " ")))
    naming = record.naming or {}
    own = " ".join(naming.get(column) or "" for column in kind.own).strip()
    if not own and not kind.without_id:
        own = names.get(record.row_key, record.row_key)
    part_of = naming.get(kind.of) if kind.of is not None else None
    of = "" if part_of is None else f" of {kind.of_word}{names.get(part_of, part_of)}"
    return _cut(f"{kind.word} {own}".strip() + of, LONGEST_ITEM)


def _cut(text: str, longest: int) -> str:
    """`text`, cut after `longest` characters with an ellipsis."""
    return text if len(text) <= longest else text[:longest] + "…"


@dataclass(frozen=True)
class _Field:
    """A field as read, its values as text, no longer than one character over what is shown."""

    name: str
    before: str | None
    after: str | None


# The digest a group of changes is known by is left out: a value with few possible ones could be guessed from it.
_FIELDS = """
    WITH record AS MATERIALIZED (
        SELECT a.action, a.before - 'group_digest' #- '{verdict,groups}' AS before,
            a.after - 'group_digest' #- '{verdict,groups}' AS after
        FROM fcon.audit a WHERE a.tenant_id = %(tenant_id)s AND a.id = %(id)s)
    SELECT coalesce(was.key, now.key) AS name, left(was.value, %(longest)s) AS before,
        left(now.value, %(longest)s) AS after
    FROM (SELECT each.key, each.value FROM record, jsonb_each_text(record.before) AS each) AS was
    FULL JOIN (SELECT each.key, each.value FROM record, jsonb_each_text(record.after) AS each) AS now
        ON now.key = was.key
    WHERE coalesce(was.key, now.key) <> ALL(%(filled)s::text[])
      AND ((SELECT record.action FROM record) <> 'update' OR was.value IS DISTINCT FROM now.value
           OR now.value = %(secret)s)
    ORDER BY name
"""


# A slice's values name it, and may be a person's: hidden when its dataset names any field personal.
_SLICE_VALUES = frozenset({"values", "values_key", "labels", "starts_at", "ends_at", "position"})


@dataclass(frozen=True)
class _SliceOf:
    """The dataset a slice is of, as the record of the slice says."""

    dataset_id: UUID


# Every record of a slice holds its dataset: a slice's dataset never changes.
_SLICE_OF = """
    SELECT (coalesce(after, before) ->> 'dataset_id')::uuid AS dataset_id FROM fcon.audit
    WHERE tenant_id = %(tenant_id)s AND id = %(id)s AND table_name = 'fcon.partition'
"""


# A readiness period's split value is a slice's value, repeated in what it waits for: never shown here.
_ALWAYS_HIDDEN = {"fcon.readiness_period": frozenset({"split_value", "waiting_for"})}


def _hidden_values(tx: Transaction, record_id: UUID) -> frozenset[str]:
    """The fields of the record a page never shows the values of, being personal: a slice's, of a dataset with personal fields.

    More than its name hides on the Data pages, whatever field the slice is split by: simpler, and never less.
    """
    slices = tx.fetch_all(_SliceOf, _SLICE_OF, {"id": record_id})
    personal = [personal_of(tx, each.dataset_id, key_field="") for each in slices]
    return _SLICE_VALUES if any(each.fields or each.is_unreadable for each in personal) else frozenset()


def audit_record(store: Store, caller: Caller, record_id: UUID) -> AuditRecord:
    """One record and the fields it changed, for an administrator; `NotFoundError` when the tenant has none."""
    require(store, caller, Action.SEE_AUDIT_LOG)
    with store.transaction(caller.context) as tx:
        record = tx.fetch_one(_Record, _RECORDS + " AND a.id = %(id)s", {"id": record_id, "naming": _NAMING})
        if record is None:
            raise NotFoundError
        params = {"id": record_id, "longest": LONGEST_VALUE + 1, "filled": list(_FILLED), "secret": SECRET}
        found = tx.fetch_all(_Field, _FIELDS, params)
        [line] = _lines(tx, [record])
        personal = _hidden_values(tx, record_id) | _ALWAYS_HIDDEN.get(record.table_name, frozenset())
    secrets = _SECRETS.get(record.table_name, frozenset())
    fields = tuple(
        _masked(field) if field.name in personal else _shown(field, is_secret=field.name in secrets) for field in found
    )
    return AuditRecord(line, record.row_key, record.request_id, fields)


def _masked(field: _Field) -> AuditField:
    """A personal field as a page shows it: that it had a value, never the value."""
    return AuditField(field.name, field.before and HIDDEN, field.after and HIDDEN)


def _shown(field: _Field, *, is_secret: bool) -> AuditField:
    """The field as a page shows it: long values cut, a secret's never there."""
    if is_secret:
        return AuditField(field.name, field.before and SECRET, field.after and SECRET)
    return AuditField(
        field.name,
        None if field.before is None else _cut(field.before, LONGEST_VALUE),
        None if field.after is None else _cut(field.after, LONGEST_VALUE),
    )
