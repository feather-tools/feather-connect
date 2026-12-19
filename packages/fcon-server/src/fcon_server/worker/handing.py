"""What a read or deliver task's host is handed of its connector's connection (connection-secrets decision 7).

The entry's definition at the task's version says which connector the task runs (a dataset's
source, a route's destination), which connection it names (`connection_of`) and its settings
schema; `task_values` gives that connection's operator values of the schema's fields and the
schema's secrets, opened with the worker's key, of the connector's side only when it was bound
from a connector package (ADR 0041). A connector naming no connection is handed nothing, as
before connections had values.
"""

from collections.abc import Mapping
from typing import Any, cast

from fcon_server.connections.for_tasks import TaskValues, task_values
from fcon_server.connections.named import connection_of, connector_of, side_of
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

NOTHING = TaskValues({}, {})


def connection_values(
    store: Store, context: Context, definition: Mapping[str, Any], key: EncryptionKey | None
) -> TaskValues:
    """The settings and secrets of the connection the entry's connector names, in the context's tenant."""
    connection = connection_of(definition)
    connector = connector_of(definition)
    if connection is None or connector is None:
        return NOTHING
    schema = cast(Mapping[str, Any] | None, connector.get("settings_schema"))
    return task_values(store, context, connection, schema, key, side_of(connector))
