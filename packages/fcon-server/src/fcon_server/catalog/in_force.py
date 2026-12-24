"""An entry's settings in force as a page shows them: who set each operator's value, by name (dashboard-pages)."""

from collections.abc import Sequence
from dataclasses import replace

from fcon_server.catalog.known_settings import Kind
from fcon_server.catalog.operator_settings import EntrySettings, InForce, entries_in_force
from fcon_server.store.transaction import Transaction
from fcon_server.users.names import names_of


def entries_by_name(tx: Transaction, kind: Kind, names: Sequence[str] | None = None) -> list[EntrySettings]:
    """Every entry of `kind` in the code, or those of `names`, sorted by name, who set each value shown by name."""
    entries = entries_in_force(tx, kind, names)
    people = names_of(tx, {str(each.changed_by) for entry in entries for each in entry.settings if each.changed_by})

    def named(each: InForce) -> InForce:
        """One setting, who set it shown by name."""
        return each if each.changed_by is None else replace(each, changed_by=people[each.changed_by])

    return [
        replace(entry, settings=tuple(map(named, entry.settings)), slices=tuple(map(named, entry.slices)))
        for entry in entries
    ]
