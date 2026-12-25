"""Hiding personal values wherever a page shows a stored record (dashboard-pages, design decision 2; R10.5, R7.6).

A dataset names its personal fields, and the one that identifies a person, in its definition. Old
versions still hold what an older definition called personal, so a field is hidden when any
definition ever recorded of the dataset names it. A definition whose list can't be read hides
every field but the key. On the Data pages hidden is hidden for everyone.
A slice is named by its records' values, so a part taken from a personal field is hidden too; the pages
of deliveries and holds give its whole name to one who may see personal data (`slice_names`).
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, cast
from uuid import UUID

from fcon_sdk.core.partitions import Field, Scheme, business_name
from fcon_server.data.versions import Dataset
from fcon_server.store.transaction import Transaction

HIDDEN = "****"
_LONGEST = 500  # characters of one value a page shows


@dataclass(frozen=True)
class Personal:
    """What of a dataset's records is personal: these fields, or every field but the key."""

    key_field: str
    fields: frozenset[str] = frozenset()
    is_unreadable: bool = False

    def hides(self, name: str) -> bool:
        """Whether the field's values are never shown."""
        return name in self.fields or (self.is_unreadable and name != self.key_field)

    def text(self, name: str, value: object) -> str:
        """The field's value as a page shows it."""
        return HIDDEN if self.hides(name) else as_text(value)

    def shown(self, fields: Mapping[str, object]) -> dict[str, str]:
        """Every field of a record as a page shows it, in the record's order; one without a value is left out."""
        return {name: self.text(name, value) for name, value in fields.items() if value is not None}

    def slice_name(self, scheme: Scheme, values: Mapping[str, object], labels: Mapping[str, str] | None) -> str:
        """The slice's name as a page shows it: the part of a personal field, or its label from code, hidden."""
        hidden = {each.name: HIDDEN for each in scheme.fields if self._hides_part(each)}
        return business_name(scheme, values, {**(labels or {}), **hidden})

    def hides_in_names(self, scheme: Scheme) -> bool:
        """Whether a part of the slices' names is hidden."""
        return any(self._hides_part(each) for each in scheme.fields)

    def _hides_part(self, part: Field) -> bool:
        """Whether the part of a slice's name is taken from a personal field; a bucket is taken from none."""
        return bool(part.source) and self.hides(part.source)


@dataclass(frozen=True)
class SliceNames:
    """How the slices of a dataset are named for one caller: whole, or with their personal parts hidden."""

    scheme: Scheme
    personal: Personal | None  # None for one who may see personal data

    def of(self, values: Mapping[str, object], labels: Mapping[str, str] | None) -> str:
        """The slice's name for the caller."""
        if self.personal is None:
            return business_name(self.scheme, values, labels)
        return self.personal.slice_name(self.scheme, values, labels)


def slice_names(tx: Transaction, dataset: Dataset, *, may_see: bool) -> SliceNames:
    """The names of the dataset's slices for a caller, who may see personal data or not (`may_see`)."""
    return SliceNames(dataset.scheme, None if may_see else personal_of(tx, dataset.id, dataset.key_field))


def destination_id(dest_id: str | None, key: str, sent_as: str | None) -> str | None:
    """A destination's id of the record `key` for one who may not see personal data.

    Hidden when it is, or can't be told not to be, another key the record was sent as: a transform may have
    made that key of a personal field. `sent_as` is None when what it was sent as is not known.
    """
    is_told = sent_as is not None and (sent_as == key or sent_as != dest_id)
    return dest_id if is_told or dest_id is None else HIDDEN


def as_text(value: object) -> str:
    """A field's value as text: a time in ISO form, a list or an object as JSON, a long one cut short."""
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, datetime | date):
        text = value.isoformat()
    elif isinstance(value, list | dict):
        text = json.dumps(value, ensure_ascii=False, default=str)
    else:
        text = str(value)
    return text if len(text) <= _LONGEST else f"{text[:_LONGEST]}…"


@dataclass(frozen=True)
class _Named:
    """What one recorded definition of the dataset calls personal, as JSON; null when it says nothing."""

    personal: Any
    person_key: Any


_DEFINITIONS = """
    SELECT DISTINCT d.definition -> 'personal' AS personal, d.definition -> 'person_key' AS person_key
    FROM fcon.catalog_definition d WHERE d.tenant_id = %(tenant_id)s AND d.entry_id = %(id)s
"""


def personal_of(tx: Transaction, dataset_id: UUID, key_field: str) -> Personal:
    """What any recorded definition of the dataset names personal."""
    fields: set[str] = set()
    is_unreadable = False
    for found in tx.fetch_all(_Named, _DEFINITIONS, {"id": dataset_id}):
        for name in _names(found.personal) + ([] if found.person_key is None else [found.person_key]):
            if isinstance(name, str):
                fields.add(name)
            else:
                is_unreadable = True
    return Personal(key_field, frozenset(fields), is_unreadable)


def _names(personal: object) -> list[object]:
    """The names a definition lists; for one whose list is no list, itself, which is no name."""
    if personal is None:
        return []
    return cast(list[object], personal) if isinstance(personal, list) else [[personal]]
