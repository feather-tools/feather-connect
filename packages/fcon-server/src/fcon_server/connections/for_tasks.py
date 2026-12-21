"""A task's connection values, for the worker to hand its host (connection-secrets decision 7).

Given the connection a read's or delivery's connector names and that connector's settings schema
(the catalog's, never the host's say-so), gives the operator's values of the schema's plain
fields as the environment's layer, and the secrets the schema names, opened with the worker's
key (`fcon_sdk.boundary.secrets.secrets_for_task`). Another connector's fields would be refused by
the host as unknown, so they are left out. A secret that cannot be opened (no key, another key,
a broken value) is left out with a warning on `fcon.worker` naming the connection and secret;
the host then ends the task saying the secret has no value. A connector package's connection
gives a task only its connector's side's values, kept as `<side>.<name>` and handed with the
prefix taken off, so the host resolves them as any connector's: a read never holds the write
side's credentials (connector-packages, design decision 4). A secret that any recorded
definition of a dataset on the connection named as its webhook's, retired or renamed since, is never
opened for a host, even when a connector's schema names
it too: it is left out with a warning (webhooks decision 3). The fields a connection's OAuth2
sign-in names, but its base address, are the worker's alone and left out too (`worker_only`); the
worker hands the host the side's access token instead (oauth2-tokens, design decision 6). A secret
saved as a sign-in's (kept with its addresses' fingerprint) is never opened for a host either,
whatever the version's declaration now says, so a later version cannot take it (A1). Never logs a value.
"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, cast

from fcon_sdk.boundary.secrets import secrets_for_task
from fcon_server.connections.named import side_name
from fcon_server.connections.sealing import CannotOpenError, EncryptionKey, Place
from fcon_server.connections.tokens import HandedToken
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store

log = logging.getLogger("fcon.worker")


@dataclass(frozen=True)
class TaskValues:
    """What a task's host is handed: `settings` as the request's `settings` (`{"environment": {...}}`), and `secrets`.

    `sign_in`, for a connection that signs in, is the request's: the scheme and the base origin;
    `handed` the token handed, which the worker marks stale when the system turns it down.
    """

    settings: dict[str, dict[str, str]]
    secrets: dict[str, str] = field(repr=False)  # never printed, as the requests' secrets
    sign_in: dict[str, object] | None = None
    handed: HandedToken | None = None


@dataclass(frozen=True)
class _Value:
    """An operator's value of one setting, not cleared."""

    setting: str
    value: str


@dataclass(frozen=True)
class _Sealed:
    """One secret's sealed bytes, the key id they were sealed under, and whether it was saved as a sign-in's."""

    secret: str
    sealed: bytes
    key_id: str
    is_sign_in: bool


_VALUES = """
    SELECT setting, value FROM fcon.connection_setting
    WHERE tenant_id = %(tenant_id)s AND connection = %(connection)s AND value IS NOT NULL
"""

_SEALED = """
    SELECT secret, sealed, key_id, addresses_fingerprint IS NOT NULL AS is_sign_in FROM fcon.connection_secret
    WHERE tenant_id = %(tenant_id)s AND connection = %(connection)s
"""


@dataclass(frozen=True)
class _Webhook:
    """The name of a secret that a dataset on the connection named as its webhook's, in any recorded version."""

    secret: str


# Every secret a recorded definition of a dataset on the connection ever named as its webhook's,
# in any package version, the dataset retired or not: a secret once a webhook's never goes to a host.
_WEBHOOK_SECRETS = """
    SELECT DISTINCT definition -> 'change' ->> 'secret' AS secret FROM fcon.catalog_definition
    WHERE tenant_id = %(tenant_id)s AND definition -> 'source' ->> 'connection' = %(connection)s
        AND definition -> 'change' ->> 'secret' IS NOT NULL
"""


def _not_webhooks(connection: str, named: dict[str, str], webhooks: set[str]) -> dict[str, str]:
    """The secrets named, less any that is a webhook's, each left out with a warning: a webhook's never goes to a host."""
    for secret in sorted(set(named) & webhooks):
        log.warning(
            "the secret %s of %s is left out: it is a webhook's secret, which never goes to a host", secret, connection
        )
    return {name: secret for name, secret in named.items() if name not in webhooks}


def _not_sign_ins(connection: str, sealed: list[_Sealed]) -> list[_Sealed]:
    """The sealed secrets less any saved as a sign-in's, each left out with a warning: a sign-in's never goes to a host."""
    for row in sealed:
        if row.is_sign_in:
            log.warning(
                "the secret %s of %s is left out: it is a sign-in's secret, which never goes to a host",
                row.secret,
                connection,
            )
    return [row for row in sealed if not row.is_sign_in]


def _opened(context: Context, connection: str, sealed: list[_Sealed], key: EncryptionKey | None) -> dict[str, str]:
    """The secrets that open with `key`, by name; each that does not is left out with a warning."""
    opened: dict[str, str] = {}
    for row in sealed:
        place = Place(context.tenant_id, connection, row.secret)
        if key is None:
            log.warning(
                "the secret %s of %s is left out: the worker has no FCON_ENCRYPTION_KEY", row.secret, connection
            )
            continue
        try:
            opened[row.secret] = key.open(bytes(row.sealed), row.key_id, place)
        except CannotOpenError as refused:
            log.warning("the secret %s of %s is left out: %s", row.secret, connection, refused)
    return opened


def task_values(  # noqa: PLR0913  # the store and context, the connection, its connector's schema and side, the key, the worker's fields
    store: Store,
    context: Context,
    connection: str,
    settings_schema: Mapping[str, Any] | None,
    key: EncryptionKey | None,
    side: str | None = None,
    worker_only: frozenset[str] = frozenset(),
) -> TaskValues:
    """The values of `connection` a task whose connector has `settings_schema` gets, in the context's tenant.

    With a `side`, only that side's values, each under its name in the connector's schema. The
    schema's fields named in `worker_only` are left out.
    """
    every = cast(Mapping[str, Mapping[str, Any]], (settings_schema or {}).get("properties", {}))
    properties = {name: schema for name, schema in every.items() if name not in worker_only}
    plain = {side_name(side, name): name for name, schema in properties.items() if "x-fcon-secret" not in schema}
    secrets = [str(schema["x-fcon-secret"]) for schema in properties.values() if "x-fcon-secret" in schema]
    named = {side_name(side, secret): secret for secret in secrets}
    with store.transaction(context) as tx:
        values = tx.fetch_all(_Value, _VALUES, {"connection": connection})
        sealed = tx.fetch_all(_Sealed, _SEALED, {"connection": connection})
        webhooks = {row.secret for row in tx.fetch_all(_Webhook, _WEBHOOK_SECRETS, {"connection": connection})}
    named = _not_webhooks(connection, named, webhooks)
    environment = {plain[row.setting]: row.value for row in values if row.setting in plain}
    # Only the schema's secrets are opened, so no other connector's secret is warned about.
    opened = _opened(
        context, connection, _not_sign_ins(connection, [row for row in sealed if row.secret in named]), key
    )
    by_schema = {named[secret]: value for secret, value in opened.items()}
    return TaskValues({"environment": environment}, secrets_for_task({"properties": properties}, by_schema))
