"""A worker's run of the installs asked for (package-install, design decisions 2 to 4; spec: package-install).

Any worker claims the oldest open install of any tenant; it builds the version's environment
from the registry, runs the load check and answers the request, never writing the catalog; a
crash gives it back, the third refuses it. The server then finishes it (`finish_install`). A
version's file is stored whole in the registry (`install_kit`); the load check is real unless a
test gives its own.
"""

import errno
import secrets
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import psycopg
import pytest
from install_kit import a_library, a_stored_version, a_version, requests_of, sha256_of

from fcon_server.registry.installing import InstallAsked, finish_install, install
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role
from fcon_server.worker.environment_cache import Kept, registry_kept
from fcon_server.worker.environments import Machine
from fcon_server.worker.installs import ClaimedInstall, Installer, claim_install, run_install
from fcon_server.worker.load_check import Crashed

pytestmark = pytest.mark.database

WORKER = Context(tenant_id="default", actor="system:worker", request_id="worker-test")


def queued(store: Store, tenant: Context, tmp_path: Path) -> UUID:
    """shop-flows 1.3 stored and asked to install; its version's id."""
    version_id = a_stored_version(store, tenant, tmp_path / "built")
    install(store, Caller(replace(tenant, actor="user:7"), Role.OPERATOR), InstallAsked("shop-flows", "1.3"))
    return version_id


def claimed_of(store: Store, tenant: Context) -> ClaimedInstall:
    """The claim of the test's tenant's install (other tests' requests may be older: each is claimed in turn)."""
    while (claimed := claim_install(store, WORKER)) is not None:
        if claimed.tenant_id == tenant.tenant_id:
            return claimed
    raise AssertionError("no install of the tenant was claimed")


def crashing(_site: Path, _module: str, _package: str, _version: str) -> Crashed:
    return Crashed("killed by a signal")


def set_tries(database_url: str, request_id: UUID, tries: int) -> None:
    """The request queued again with `tries` spent, as after that many claims."""
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "UPDATE fcon.install_request SET state = 'queued', claim_token = NULL, lease_ends_at = NULL, tries = %s"
            " WHERE id = %s",
            [tries, request_id],
        )


def test_an_install_is_claimed_by_any_worker_in_its_tenant(store: Store, tenant: Context, tmp_path: Path):
    version_id = queued(store, tenant, tmp_path)

    claimed = claimed_of(store, tenant)

    assert (claimed.version_id, claimed.tries) == (version_id, 1)
    assert [each.state for each in requests_of(store, tenant, version_id)] == ["claimed"]


def test_a_loaded_version_is_answered_then_installed_by_the_server(
    store: Store, tenant: Context, tmp_path: Path, database_url: str
):
    version_id = queued(store, tenant, tmp_path)
    claimed = claimed_of(store, tenant)

    run_install(store, WORKER, claimed, Installer(tmp_path / "cache"))

    assert [each.state for each in requests_of(store, tenant, version_id)] == ["answered"]
    assert finish_install(store, tenant, claimed.id)
    with psycopg.connect(database_url) as connection:
        flows = connection.execute(
            "SELECT name FROM fcon.catalog_entry WHERE tenant_id = %s AND kind = 'flow'", [tenant.tenant_id]
        ).fetchall()
    assert flows == [("shop-flows.orders-copy",)]


def test_a_crash_gives_the_install_back(store: Store, tenant: Context, tmp_path: Path):
    version_id = queued(store, tenant, tmp_path)

    run_install(store, WORKER, claimed_of(store, tenant), Installer(tmp_path / "cache", load=crashing))

    assert [(each.state, each.tries) for each in requests_of(store, tenant, version_id)] == [("queued", 1)]


def test_a_system_error_building_the_environment_gives_the_install_back(
    store: Store, tenant: Context, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A full disk, or a wheel with a file and a folder of the same name: tried again, as a crash is."""

    def full_disk(*_: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("fcon_server.worker.installs.build_environment", full_disk)
    version_id = queued(store, tenant, tmp_path)

    run_install(store, WORKER, claimed_of(store, tenant), Installer(tmp_path / "cache"))

    assert [(each.state, each.tries) for each in requests_of(store, tenant, version_id)] == [("queued", 1)]


def test_the_third_crash_refuses_the_install(store: Store, tenant: Context, tmp_path: Path, database_url: str):
    version_id = queued(store, tenant, tmp_path)
    set_tries(database_url, requests_of(store, tenant, version_id)[0].id, 2)
    claimed = claimed_of(store, tenant)

    run_install(store, WORKER, claimed, Installer(tmp_path / "cache", load=crashing))
    finish_install(store, tenant, claimed.id)

    with psycopg.connect(database_url) as connection:
        found = connection.execute(
            "SELECT state, refused_check, refused_problem FROM fcon.install_request WHERE id = %s", [claimed.id]
        ).fetchone()
    assert found == (
        "done",
        "load",
        "its process crashed 3 times when its code was imported; the last time it was killed by a signal",
    )


def test_a_claim_past_the_third_try_refuses_without_loading(
    store: Store, tenant: Context, tmp_path: Path, database_url: str
):
    version_id = queued(store, tenant, tmp_path)
    set_tries(database_url, requests_of(store, tenant, version_id)[0].id, 3)
    claimed = claimed_of(store, tenant)
    loaded: list[str] = []

    def noting(site: Path, module: str, package: str, version: str) -> bytes:
        loaded.append(module)
        return b""

    run_install(store, WORKER, claimed, Installer(tmp_path / "cache", load=noting))

    assert loaded == []
    assert [each.state for each in requests_of(store, tenant, version_id)] == ["answered"]


def test_a_library_with_no_wheel_for_this_machine_is_answered_as_a_refusal(
    store: Store, tenant: Context, tmp_path: Path, database_url: str
):
    version_id = queued(store, tenant, tmp_path)
    claimed = claimed_of(store, tenant)
    a_library(store, tenant, version_id, "fast-sums", "cp314-cp314-manylinux_2_28_ppc64le")

    run_install(store, WORKER, claimed, Installer(tmp_path / "cache", Machine("x86_64", "glibc")))

    with psycopg.connect(database_url) as connection:
        found = connection.execute(
            "SELECT state, refused_check FROM fcon.install_request WHERE id = %s", [claimed.id]
        ).fetchone()
    assert found == ("answered", "environment")


def test_an_install_claimed_again_meanwhile_is_left_to_its_new_worker(
    store: Store, tenant: Context, tmp_path: Path, database_url: str
):
    version_id = queued(store, tenant, tmp_path)
    first = claimed_of(store, tenant)
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "UPDATE fcon.install_request SET lease_ends_at = now() - interval '1 second' WHERE id = %s", [first.id]
        )
    claimed_of(store, tenant)

    run_install(store, WORKER, first, Installer(tmp_path / "cache", load=crashing))

    assert [(each.state, each.tries) for each in requests_of(store, tenant, version_id)] == [("claimed", 2)]


def test_the_registry_says_which_cached_versions_are_installed_or_needed(store: Store, tenant: Context):
    package = f"shop-{secrets.token_hex(4)}"  # checksums no other test's version has, in any tenant
    installed_id = a_version(store, tenant, "1.2", package=package)
    a_version(store, tenant, "1.3", package=package)
    caller = Caller(replace(tenant, actor="user:7"), Role.OPERATOR)
    install(store, caller, InstallAsked(package, "1.3"))
    with store.transaction(tenant) as tx:
        tx.execute(
            "UPDATE fcon.published_version SET installed_at = statement_timestamp()"
            " WHERE tenant_id = %(tenant_id)s AND id = %(id)s",
            {"id": installed_id},
        )
    checksums = [sha256_of(f"{package} 1.2"), sha256_of(f"{package} 1.3"), "f" * 64]

    kept = registry_kept(store, WORKER)(checksums)

    assert kept == {checksums[0]: Kept(True, False), checksums[1]: Kept(False, True)}
