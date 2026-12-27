"""What a read, deliver or event seal task's host is handed of its connector's connection (connection-secrets decision 7).

The entry's definition at the task's version says which connector the task runs (a dataset's
source, a route's destination), which connection it names (`connection_of`) and its settings
schema; `task_values` gives that connection's operator values of the schema's fields and the
schema's secrets, opened with the worker's key, of the connector's side only when it was bound
from a connector package (ADR 0041). A connector naming no connection is handed nothing, as
before connections had values.

A connector whose connection signs in is handed, instead of the fields its sign-in names but its
base address, the request's `sign_in` and the one secret it sends (`connections.signing_in`): an
OAuth2 side's access token, from the shared token service, or the key or password its operator
chose to sign in with. The sign-in is made ready before the host starts, which may instead say it
failed or the task must wait (oauth2-tokens, design decisions 5 and 6; http-connector, design
decision 2).
"""

from collections.abc import Mapping
from typing import Any, cast

from fcon_server.connections.for_tasks import TaskValues, task_values
from fcon_server.connections.named import connection_of, connector_of, side_of
from fcon_server.connections.signing_in import HostSignIn, sign_side_in, worker_only
from fcon_server.connections.tokens import SignInFailed, SignInKit, WaitForSignIn
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

NOTHING = TaskValues({}, {})


def connection_values(
    store: Store, context: Context, definition: Mapping[str, Any], kit: SignInKit
) -> TaskValues | SignInFailed | WaitForSignIn:
    """The settings and secrets of the connection the entry's connector names, in the context's tenant.

    For a connector that signs in, with what its host signs in with; or why its sign-in failed, or
    how long its task waits for one. `kit` holds the worker's key and the development setting.
    """
    connection = connection_of(definition)
    connector = connector_of(definition)
    if connection is None or connector is None:
        return NOTHING
    schema = cast(Mapping[str, Any] | None, connector.get("settings_schema"))
    values = task_values(store, context, connection, schema, kit.key, side_of(connector), worker_only(connector))
    signed = sign_side_in(store, context, connector, kit)
    if signed is None:
        return values
    if not isinstance(signed, HostSignIn):
        return signed
    return TaskValues(values.settings, {**values.secrets, **signed.secrets}, signed.sign_in, signed.handed)
