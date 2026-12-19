"""The registry's limits (package-registry, design decision 6; spec: Publishing has limits).

A file is refused over its cap before it is read, a publish over the token's or user's rate, and
a file that would go over the tenant's quota; each refusal names the limit and that an
administrator can raise it. With no row, the defaults: a 500 MB file, a 10 GB registry and 20
publishes an hour. The checks are pure; reading the limits and what is stored are marked.
"""

import hashlib
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from fcon_server.registry.limits import (
    DEFAULTS,
    Limits,
    check_file_size,
    check_quota,
    check_rate,
    lock_and_measure,
    publishes_in_the_last_hour,
    read_limits,
    shown_bytes,
)
from fcon_server.registry.refusals import PublishRefusedError
from fcon_server.registry.storage import PostgresStorage, reserve_file
from fcon_server.store.clock import FixedClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.tables import PACKAGE, PUBLISHED_VERSION, REGISTRY_LIMIT
from fcon_server.store.transaction import ConnectionSource, Store


def test_the_defaults_are_a_500_mb_file_a_10_gb_registry_and_20_publishes_an_hour():
    assert DEFAULTS == Limits(file_bytes=500_000_000, quota_bytes=10_000_000_000, publishes_per_hour=20)


@pytest.mark.parametrize(
    ("size", "shown"),
    [(999, "999 bytes"), (1_500, "1.5 kB"), (500_000_000, "500 MB"), (10_000_000_000, "10 GB")],
    ids=["bytes", "kilobytes", "megabytes", "gigabytes"],
)
def test_a_size_is_shown_in_the_unit_a_person_reads(size: int, shown: str):
    assert shown_bytes(size) == shown


def test_a_file_at_the_cap_is_allowed():
    check_file_size(500_000_000, DEFAULTS)


def test_a_file_over_the_cap_is_refused_naming_the_cap_and_who_raises_it():
    with pytest.raises(PublishRefusedError) as refused:
        check_file_size(500_000_001, DEFAULTS)

    assert refused.value.check == "size"
    assert "500 MB" in refused.value.problem and "administrator" in refused.value.fix


def test_a_twentieth_publish_in_an_hour_is_allowed():
    check_rate(19, DEFAULTS, "token:1")


def test_a_tokens_twenty_first_publish_in_an_hour_is_refused():
    with pytest.raises(PublishRefusedError, match="the token may publish 20 versions an hour") as refused:
        check_rate(20, DEFAULTS, "token:1")

    assert refused.value.check == "rate" and "administrator" in refused.value.fix


def test_a_users_rate_is_the_users():
    with pytest.raises(PublishRefusedError, match="the user may publish 20 versions an hour"):
        check_rate(20, DEFAULTS, "user:1")


def test_a_registry_within_its_quota_is_allowed():
    check_quota(10_000_000_000, DEFAULTS)


def test_a_registry_over_its_quota_is_refused_saying_an_administrator_can_raise_it():
    with pytest.raises(PublishRefusedError, match="the registry's quota of 10 GB is used up") as refused:
        check_quota(10_000_000_001, DEFAULTS)

    assert refused.value.check == "quota" and "an administrator can raise it" in refused.value.fix


def test_a_refusal_reads_as_its_problem():
    assert str(PublishRefusedError("size", "too big", "Make it smaller.")) == "too big"


NOW = datetime(2026, 12, 19, 18, 0, tzinfo=UTC)


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(NOW)


@pytest.fixture
def at_now(store_source: ConnectionSource, clock: FixedClock) -> Store:
    return Store(store_source, clock, new_id)


@pytest.mark.database
def test_a_tenant_with_no_limits_set_has_the_defaults(store: Store, tenant: Context):
    with store.transaction(tenant) as tx:
        assert read_limits(tx) == DEFAULTS


@pytest.mark.database
def test_a_limit_set_replaces_its_default_alone(store: Store, tenant: Context):
    with store.transaction(tenant) as tx:
        tx.insert(REGISTRY_LIMIT, {"quota_bytes": 1_000})

    with store.transaction(tenant) as tx:
        assert read_limits(tx) == replace(DEFAULTS, quota_bytes=1_000)


@pytest.mark.database
def test_the_quota_counts_every_file_the_tenant_stores(store: Store, tenant: Context):
    PostgresStorage(store, tenant).write(_sha(b"abc"), [b"abc"], 3)
    PostgresStorage(store, tenant).write(_sha(b"defgh"), [b"defgh"], 5)

    with store.transaction(tenant) as tx:
        assert lock_and_measure(tx) == (DEFAULTS, 8)


@pytest.mark.database
def test_measuring_the_registry_twice_adds_its_row_once(store: Store, tenant: Context):
    for _ in range(2):
        with store.transaction(tenant) as tx:
            lock_and_measure(tx)

    with store.transaction(tenant) as tx:
        assert read_limits(tx) == DEFAULTS


@pytest.mark.database
def test_the_rate_counts_the_actors_versions_of_the_last_hour(at_now: Store, tenant: Context, clock: FixedClock):
    token = replace(tenant, actor="token:ci")
    clock.at = NOW - timedelta(minutes=61)
    _a_version(at_now, token, "1.0")
    clock.at = NOW - timedelta(minutes=59)
    _a_version(at_now, token, "1.1")
    _a_version(at_now, replace(tenant, actor="user:someone"), "1.2")
    clock.at = NOW

    with at_now.transaction(token) as tx:
        assert publishes_in_the_last_hour(tx, "token:ci") == 1


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class PackageId:
    id: UUID


def _a_version(store: Store, context: Context, version: str) -> None:
    """Adds an incomplete version of "shop-flows", created by the context's actor at the store's time."""
    with store.transaction(context) as tx:
        tx.insert_if_absent(PACKAGE, {"name": "shop-flows"})
        package = tx.fetch_one(
            PackageId, "SELECT id FROM fcon.package WHERE tenant_id = %(tenant_id)s AND name = 'shop-flows'"
        )
        assert package is not None
        reserve_file(tx, "a" * 64)
        tx.insert(
            PUBLISHED_VERSION,
            {"package_id": package.id, "version": version, "checksum": "a" * 64, "state": "incomplete"},
        )
