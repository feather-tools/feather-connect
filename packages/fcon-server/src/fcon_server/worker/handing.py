"""What a read, deliver or event seal task's host is handed of its connector's connection (connection-secrets decision 7).

The entry's definition at the task's version says which connector the task runs (a dataset's
source, a route's destination), which connection it names (`connection_of`) and its settings
schema; `task_values` gives that connection's operator values of the schema's fields and the
schema's secrets, opened with the worker's key, of the connector's side only when it was bound
from a connector package (ADR 0041). A connector naming no connection is handed nothing, as
before connections had values.

A connector whose package's connection signs in with OAuth2 is handed, instead of the fields its
sign-in names but its base address, the side's access token as the secret `access_token` and the
request's `sign_in`, its scheme and base origin; the token comes from the shared token service
before the host starts, which may instead say the sign-in failed or the task must wait
(oauth2-tokens, design decisions 5 and 6).
"""

from collections.abc import Mapping
from typing import Any, cast

from fcon_sdk.kit.sign_in import ACCESS_TOKEN
from fcon_server.connections.for_tasks import TaskValues, task_values
from fcon_server.connections.named import connection_of, connector_of, side_of
from fcon_server.connections.sign_in_values import side_sign_in
from fcon_server.connections.tokens import (
    HandedToken,
    SignInFailed,
    SignInKit,
    Token,
    WaitForSignIn,
    get_side_token,
)
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

NOTHING = TaskValues({}, {})


def connection_values(
    store: Store, context: Context, definition: Mapping[str, Any], kit: SignInKit
) -> TaskValues | SignInFailed | WaitForSignIn:
    """The settings and secrets of the connection the entry's connector names, in the context's tenant.

    For a connector that signs in, with the side's access token; or why its sign-in failed, or
    how long its task waits for one. `kit` holds the worker's key and the development setting.
    """
    connection = connection_of(definition)
    connector = connector_of(definition)
    if connection is None or connector is None:
        return NOTHING
    schema = cast(Mapping[str, Any] | None, connector.get("settings_schema"))
    side = side_sign_in(connector)
    worker_only = frozenset[str]() if side is None else side.declaration.worker_only()
    values = task_values(store, context, connection, schema, kit.key, side_of(connector), worker_only)
    if side is None:
        return values
    token = get_side_token(store, context, side, kit)
    if not isinstance(token, Token):
        return token
    sign_in: dict[str, object] = {"scheme": token.scheme, "origin": token.origin, "allow_http": kit.allow_http}
    handed = HandedToken(side.connection, side.side, token.token_id)
    return TaskValues(values.settings, {**values.secrets, ACCESS_TOKEN: token.access_token}, sign_in, handed)
