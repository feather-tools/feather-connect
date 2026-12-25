"""The registry's limits (package-registry, design decision 6; spec: Publishing has limits).

A file's cap, checked against the declared length before a byte is read; the tenant's quota,
checked by adding up the bytes of every chunk it keeps, complete files and incomplete ones alike,
under a lock on its `fcon.registry_limit` row; the rate, counted from the publish attempts the same
token or user made in the last hour, refused and cut-off ones included (`note_attempt`), so a leaked
token can't fill the disk with uploads it breaks off (review round 1). Each limit is the
tenant's row's value, or the default when the row or its value is missing. A refusal names the
limit and that an administrator can raise it (`fcon registry limits`). The checks are pure; the
reads take the caller's transaction.
"""

from dataclasses import dataclass
from datetime import timedelta

from fcon_server.registry.refusals import PublishRefusedError
from fcon_server.store.tables import PUBLISH_ATTEMPT, REGISTRY_LIMIT
from fcon_server.store.transaction import Transaction

RAISE_IT = "an administrator can raise it on the server's machine with fcon registry limits"
_HOUR = timedelta(hours=1)
_UNITS = ((1_000_000_000, "GB"), (1_000_000, "MB"), (1_000, "kB"))


@dataclass(frozen=True)
class Limits:
    """A tenant's limits: a file's most bytes, the registry's most bytes, and publishes an hour per token or user."""

    file_bytes: int
    quota_bytes: int
    publishes_per_hour: int


# The defaults (design decision 6): a 500 MB file, a 10 GB registry, 20 publishes an hour.
DEFAULTS = Limits(file_bytes=500_000_000, quota_bytes=10_000_000_000, publishes_per_hour=20)


def shown_bytes(size: int) -> str:
    """A size as a person reads it, in decimal units: "500 MB", "1.5 kB", "999 bytes"."""
    for unit_bytes, unit in _UNITS:
        if size >= unit_bytes:
            return f"{size / unit_bytes:g} {unit}"
    return f"{size} bytes"


def oversized(length: int, limits: Limits) -> PublishRefusedError:
    """The refusal of a file of `length` bytes, over the file cap (check "size")."""
    return PublishRefusedError(
        "size",
        f"the file has {shown_bytes(length)}, and a file may have at most {shown_bytes(limits.file_bytes)}",
        f"Leave the libraries out of the file, or ask an administrator: {RAISE_IT}.",
    )


def check_file_size(length: int, limits: Limits) -> None:
    """Refuses a file of `length` bytes over the file cap (check "size")."""
    if length <= limits.file_bytes:
        return
    raise oversized(length, limits)


def check_rate(published: int, limits: Limits, actor: str) -> None:
    """Refuses a publish by `actor` when it has tried `published` times in the last hour, as many as it may (check "rate")."""
    if published < limits.publishes_per_hour:
        return
    who = "token" if actor.startswith("token:") else "user"
    raise PublishRefusedError(
        "rate",
        f"the {who} may publish {limits.publishes_per_hour} versions an hour, and has tried {published} times",
        f"Publish again within the hour, or ask an administrator: {RAISE_IT}.",
    )


def check_quota(stored: int, limits: Limits) -> None:
    """Refuses a registry holding `stored` bytes, more than its quota (check "quota")."""
    if stored <= limits.quota_bytes:
        return
    raise PublishRefusedError(
        "quota",
        f"the registry's quota of {shown_bytes(limits.quota_bytes)} is used up: it would hold {shown_bytes(stored)}",
        f"Ask an administrator, as {RAISE_IT}.",
    )


@dataclass(frozen=True)
class _Row:
    """The tenant's limits row, a null value meaning the default."""

    file_bytes: int | None
    quota_bytes: int | None
    publishes_per_hour: int | None


@dataclass(frozen=True)
class _Stored:
    """The bytes of every chunk the tenant keeps."""

    stored: int


@dataclass(frozen=True)
class _Count:
    """How many rows a count found."""

    count: int


_LIMITS = """
    SELECT file_bytes, quota_bytes, publishes_per_hour FROM fcon.registry_limit WHERE tenant_id = %(tenant_id)s
"""
# A complete file counts its recorded size; an incomplete one the bytes received so far.
_STORED = """
    SELECT (
        (SELECT coalesce(sum(size), 0) FROM fcon.stored_file WHERE tenant_id = %(tenant_id)s AND is_complete)
        + (SELECT coalesce(sum(octet_length(c.data)), 0)
           FROM fcon.stored_file_chunk c
           JOIN fcon.stored_file f ON f.tenant_id = c.tenant_id AND f.sha256 = c.sha256
           WHERE c.tenant_id = %(tenant_id)s AND f.tenant_id = %(tenant_id)s AND NOT f.is_complete)
    )::bigint AS stored
"""
# What one file already counts in `_STORED`: its size when complete, else the chunks that arrived.
_KEPT_UNDER = """
    SELECT (CASE WHEN f.is_complete THEN f.size
        ELSE (SELECT coalesce(sum(octet_length(c.data)), 0) FROM fcon.stored_file_chunk c
              WHERE c.tenant_id = %(tenant_id)s AND c.sha256 = f.sha256) END)::bigint AS stored
    FROM fcon.stored_file f
    WHERE f.tenant_id = %(tenant_id)s AND f.sha256 = %(sha256)s
"""
_ATTEMPTS = """
    SELECT count(*) AS count FROM fcon.publish_attempt
    WHERE tenant_id = %(tenant_id)s AND created_by = %(actor)s AND created_at > %(since)s
"""


def _limits_of(row: _Row | None) -> Limits:
    """The limits a row gives, each missing one the default."""
    if row is None:
        return DEFAULTS
    return Limits(
        file_bytes=row.file_bytes or DEFAULTS.file_bytes,
        quota_bytes=row.quota_bytes or DEFAULTS.quota_bytes,
        publishes_per_hour=row.publishes_per_hour or DEFAULTS.publishes_per_hour,
    )


def read_limits(tx: Transaction) -> Limits:
    """The tenant's limits, each one not set the default."""
    return _limits_of(tx.fetch_one(_Row, _LIMITS))


def lock_limits(tx: Transaction) -> Limits:
    """The tenant's limits, read under a lock on its limits row, added first if missing.

    Publishes that count, measure and note under it take turns: two can't both pass a check on
    what the other has not committed yet (the rate's last attempt of the hour, the quota's room).
    """
    tx.insert_if_absent(REGISTRY_LIMIT, {})
    return _limits_of(tx.fetch_one(_Row, _LIMITS + " FOR UPDATE"))


def lock_and_measure(tx: Transaction) -> tuple[Limits, int]:
    """The tenant's limits and the bytes it keeps, incomplete files' included, read under a lock on its limits row.

    The row is added first if it is missing, so two publishes measuring at once take turns, and
    the second sees the first's file.
    """
    return lock_limits(tx), stored_bytes(tx)


def stored_bytes(tx: Transaction) -> int:
    """The bytes the tenant keeps, incomplete files' included, read under no lock: to show, not to check."""
    measured = tx.fetch_one(_Stored, _STORED)
    return 0 if measured is None else measured.stored


def kept_under(tx: Transaction, sha256: str) -> int:
    """The bytes the tenant's measure already counts for the file `sha256`: a repeated upload's own, 0 for none."""
    found = tx.fetch_one(_Stored, _KEPT_UNDER, {"sha256": sha256})
    return 0 if found is None else found.stored


def note_attempt(tx: Transaction) -> None:
    """Records a publish attempt by the context's actor, which the rate counts whatever becomes of it."""
    tx.insert(PUBLISH_ATTEMPT, {})


def publishes_in_the_last_hour(tx: Transaction, actor: str) -> int:
    """How many publishes `actor` attempted in the hour before the store's time, by the store's clock."""
    found = tx.fetch_one(_Count, _ATTEMPTS, {"actor": actor, "since": tx.now() - _HOUR})
    return 0 if found is None else found.count


def admit(tx: Transaction, length: int, actor: str) -> Limits:
    """Lets `actor` try to publish a file of `length` bytes, and notes the attempt; gives the limits.

    Raises `PublishRefusedError` for a file over the cap, or an actor over the hour's rate.
    """
    limits = lock_limits(tx)
    check_file_size(length, limits)
    check_rate(publishes_in_the_last_hour(tx, actor), limits, actor)
    note_attempt(tx)
    return limits
