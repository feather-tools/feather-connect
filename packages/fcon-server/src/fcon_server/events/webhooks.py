"""Taking a webhook's request: checking its signature, then storing its events (webhooks decisions 2 to 5; ADR 0043).

`take_webhook` does it all in one short transaction, as `system:webhook` in the request's tenant:
it reads the pushed dataset asked for, its signature scheme and its secret's name, opens the
secret (a secret of the source's connection, sealed under FCON_ENCRYPTION_KEY), checks the
signature over the request's exact body, and only then parses the body and stores its events
through the inbox. Every refusal before a good signature is a `NotSignedError` whose reason is for
the log only, never the sender's answer. The schemes the hub checks are one table, `SCHEMES`.
"""

import hashlib
import hmac
from collections.abc import Callable
from dataclasses import dataclass

from fcon_server.connections.sealing import CannotOpenError, EncryptionKey, Place
from fcon_server.events.envelope import events_in
from fcon_server.events.inbox import NotPushedError, PushedDataset, StoredCounts, pushed_dataset, store_events
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store, Transaction

ACTOR = "system:webhook"
SIGNATURE_HEADER = "x-fcon-signature"
LARGEST_REQUEST = 1024 * 1024  # bytes of a request's body: 1 MiB (decision 5)

type Check = Callable[[bytes, str, str | None], bool]


def _hmac_sha256(body: bytes, secret: str, signature: str | None) -> bool:
    """Whether `signature` is `sha256=` and the hex HMAC-SHA256 of `body` under `secret`, compared in constant time."""
    if signature is None or not signature.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature.removeprefix("sha256=").encode(), expected.encode())


SCHEMES: dict[str, Check] = {"hmac-sha256": _hmac_sha256}
"""Each signature scheme the code may name (`fcon_sdk.change_detection.SIGNATURE_SCHEMES`), by name, to its check."""


class NotSignedError(Exception):
    """A request refused before its signature was found good; `reason` says why, for the log only."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class _Sealed:
    """A secret's sealed bytes and the key id they were sealed under."""

    sealed: bytes
    key_id: str


_SEALED = """
    SELECT sealed, key_id FROM fcon.connection_secret
    WHERE tenant_id = %(tenant_id)s AND connection = %(connection)s AND secret = %(secret)s
"""


def _webhook(tx: Transaction, name: str) -> tuple[PushedDataset, str, str, Check]:
    """The pushed dataset `name`, its connection, its secret's name and its scheme's check.

    Raises `NotSignedError` when the catalog has no such dataset, it is not fed by events, the code
    no longer declares it, or its code names no webhook secret.
    """
    try:
        dataset = pushed_dataset(tx, name)
    except LookupError:
        raise NotSignedError("the catalog has no such dataset") from None
    except NotPushedError:
        raise NotSignedError("the dataset is not fed by events") from None
    if not dataset.is_in_code:
        raise NotSignedError("the dataset is no longer in the code")
    check = SCHEMES.get(dataset.signature or "")
    if dataset.webhook_secret is None or dataset.connection is None or check is None:
        raise NotSignedError("its code names no webhook secret")
    return dataset, dataset.connection, dataset.webhook_secret, check


def _secret(tx: Transaction, connection: str, secret: str, key: EncryptionKey | None) -> str:
    """The webhook secret's value, opened with `key`.

    Raises `NotSignedError` when the secret is not set, the server has no key, or it does not open.
    """
    found = tx.fetch_one(_Sealed, _SEALED, {"connection": connection, "secret": secret})
    if found is None:
        raise NotSignedError(f"the webhook's secret {secret} is not set")
    if key is None:
        raise NotSignedError("the server has no FCON_ENCRYPTION_KEY to open the webhook's secret")
    try:
        return key.open(bytes(found.sealed), found.key_id, Place(tx.tenant_id, connection, secret))
    except CannotOpenError as refused:
        raise NotSignedError(f"the webhook's secret {secret} cannot be opened: {refused}") from None


def take_webhook(  # noqa: PLR0913  # the store and context, the key, and the request's dataset, body and signature
    store: Store, context: Context, key: EncryptionKey | None, name: str, body: bytes, signature: str | None
) -> StoredCounts:
    """Stores the events of a request to the dataset `name`'s webhook, once its signature is good.

    Raises `NotSignedError` for every refusal before a good signature, then the envelope's
    `BodyNotJsonError` or the inbox's `EventRefusedError`; nothing of a refused request is stored.
    """
    with store.transaction(context) as tx:
        dataset, connection, secret_name, check = _webhook(tx, name)
        if not check(body, _secret(tx, connection, secret_name, key), signature):
            raise NotSignedError("its signature is missing or wrong")
        return store_events(tx, dataset, events_in(body))
