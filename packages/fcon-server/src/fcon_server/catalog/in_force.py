"""An entry's settings in force as its page shows them: who set each operator's value, by name (dashboard-pages).

For the pages of a flow, a route and a dataset (spec: catalog-and-settings).
"""

from collections.abc import Mapping, Sequence
from dataclasses import replace

from fcon_server.catalog.known_settings import Kind
from fcon_server.catalog.operator_settings import (
    EntrySettings,
    InForce,
    NoSuchEntryError,
    effective_settings,
    entries_in_force,
)
from fcon_server.store.transaction import Store, Transaction
from fcon_server.users.names import names_of
from fcon_server.users.rights import Caller


def entries_by_name(tx: Transaction, kind: Kind, names: Sequence[str] | None = None) -> list[EntrySettings]:
    """Every entry of `kind` in the code, or those of `names`, sorted by name, who set each value shown by name."""
    entries = entries_in_force(tx, kind, names)
    people = names_of(tx, _who_set(entries))
    return [_by_name(entry, people) for entry in entries]


def shown_settings(store: Store, caller: Caller, name: str, kind: Kind) -> EntrySettings:
    """The settings in force of the entry `name` of this `kind`, one no longer in the code too, for anyone who may see settings.

    Raises `NoSuchEntryError` when the catalog has none of the name and kind.
    """
    entry = effective_settings(store, caller, name)
    if entry.kind is not kind:
        raise NoSuchEntryError(name)
    with store.transaction(caller.context) as tx:
        people = names_of(tx, _who_set([entry]))
    return _by_name(entry, people)


def _who_set(entries: Sequence[EntrySettings]) -> set[str]:
    """Who set the operator's values of the entries, as their rows say it."""
    return {each.changed_by for entry in entries for each in entry.settings if each.changed_by is not None}


def _by_name(entry: EntrySettings, people: Mapping[str, str]) -> EntrySettings:
    """The entry with who set each operator's value shown by name."""

    def named(each: InForce) -> InForce:
        """One setting, who set it shown by name."""
        return each if each.changed_by is None else replace(each, changed_by=people[each.changed_by])

    return replace(entry, settings=tuple(map(named, entry.settings)), slices=tuple(map(named, entry.slices)))
