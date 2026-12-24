"""An entry's settings in force as its page shows them, who set each by name (dashboard-pages; spec: catalog-and-settings).

For the pages of a dataset; `flows` does the same for every flow at once.
"""

from fcon_server.catalog.flows import by_name
from fcon_server.catalog.known_settings import Kind
from fcon_server.catalog.operator_settings import EntrySettings, NoSuchEntryError, effective_settings
from fcon_server.store.transaction import Store
from fcon_server.users.names import names_of
from fcon_server.users.rights import Caller


def shown_settings(store: Store, caller: Caller, name: str, kind: Kind) -> EntrySettings:
    """The settings in force of the entry `name` of this `kind`, for anyone who may see settings.

    Raises `NoSuchEntryError` when the catalog has none of the name and kind.
    """
    entry = effective_settings(store, caller, name)
    if entry.kind is not kind:
        raise NoSuchEntryError(name)
    with store.transaction(caller.context) as tx:
        names = names_of(tx, {each.changed_by for each in entry.settings if each.changed_by is not None})
    return by_name(entry, names)
