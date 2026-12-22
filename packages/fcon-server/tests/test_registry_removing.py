"""Withdrawing and uninstalling a version (package-install, design decision 7; spec: package-install).

A withdrawn version keeps its row; its file's bytes go when it is not installed, and so do those
of each library no kept version uses, unless a publish is under way. An uninstalled version keeps
its catalog and its file, unless it is withdrawn; unfinished work keeps it installed. The
registry's rows are written through the store as a publish leaves them (`install_kit`).
"""

import threading
import time
from dataclasses import replace
from uuid import UUID

import psycopg
import pytest
from install_kit import a_library, a_version, answer_of, answered, sha256_of

from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.registry.install_refusals import VersionActionRefusedError
from fcon_server.registry.installing import InstallAsked, finish_install, install
from fcon_server.registry.removing import Removed, uninstall, withdraw
from fcon_server.registry.storage import empty_file
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, NotAllowedError, Role

pytestmark = pytest.mark.database


def operator(context: Context) -> Caller:
    return Caller(replace(context, actor="user:7", reason="a bad release"), Role.OPERATOR)


def installed(store: Store, context: Context, version: str = "1.3") -> UUID:
    """A version of shop-flows installed, its flow orders-sync in the catalog."""
    version_id = a_version(store, context, version)
    install(store, operator(context), InstallAsked("shop-flows", version))
    finish_install(store, context, answered(store, context, version_id, answer=answer_of(version=version)))
    return version_id


def row_of(database_url: str, version_id: UUID) -> tuple[object, ...]:
    with psycopg.connect(database_url) as connection:
        found = connection.execute(
            "SELECT v.state, v.installed_at IS NOT NULL, f.is_complete FROM fcon.published_version v"
            " JOIN fcon.stored_file f ON f.tenant_id = v.tenant_id AND f.sha256 = v.checksum WHERE v.id = %s",
            [version_id],
        ).fetchone()
    assert found is not None
    return found


def is_whole(database_url: str, context: Context, sha256: str) -> bool:
    with psycopg.connect(database_url) as connection:
        found = connection.execute(
            "SELECT is_complete FROM fcon.stored_file WHERE tenant_id = %s AND sha256 = %s", [context.tenant_id, sha256]
        ).fetchone()
    assert found is not None
    return bool(found[0])


# Withdrawing.


def test_a_withdrawn_version_not_installed_loses_its_files_bytes(store: Store, tenant: Context, database_url: str):
    version_id = a_version(store, tenant)

    removed = withdraw(store, operator(tenant), "shop-flows", "1.3")

    assert removed == Removed("shop-flows", "1.3", sha256_of("shop-flows 1.3"), file_removed=True)
    assert row_of(database_url, version_id) == ("withdrawn", False, False)


def test_a_withdrawn_version_that_is_installed_stays_installed(store: Store, tenant: Context, database_url: str):
    version_id = installed(store, tenant)

    assert not withdraw(store, operator(tenant), "shop-flows", "1.3").file_removed
    assert row_of(database_url, version_id) == ("withdrawn", True, True)


def test_withdrawing_twice_says_it_is_withdrawn_already(store: Store, tenant: Context):
    a_version(store, tenant)
    withdraw(store, operator(tenant), "shop-flows", "1.3")

    assert withdraw(store, operator(tenant), "shop-flows", "1.3").already


def test_a_version_being_installed_is_not_withdrawn(store: Store, tenant: Context):
    a_version(store, tenant)
    install(store, operator(tenant), InstallAsked("shop-flows", "1.3"))

    with pytest.raises(VersionActionRefusedError, match=r"shop-flows 1\.3 is being installed"):
        withdraw(store, operator(tenant), "shop-flows", "1.3")


def test_a_library_only_the_withdrawn_version_used_loses_its_bytes(store: Store, tenant: Context, database_url: str):
    withdrawn_id = a_version(store, tenant, "1.3")
    kept_id = a_version(store, tenant, "1.4")
    only_its = a_library(store, tenant, withdrawn_id, "tidy-dates")
    shared = a_library(store, tenant, withdrawn_id, "round-sums")
    a_library(store, tenant, kept_id, "round-sums")

    removed = withdraw(store, operator(tenant), "shop-flows", "1.3")

    assert removed.libraries_removed == 1
    assert (is_whole(database_url, tenant, only_its), is_whole(database_url, tenant, shared)) == (False, True)


def test_no_library_loses_its_bytes_while_a_publish_is_under_way(store: Store, tenant: Context, database_url: str):
    withdrawn_id = a_version(store, tenant, "1.3")
    library = a_library(store, tenant, withdrawn_id)
    a_version(store, tenant, "1.5", state="incomplete")

    assert withdraw(store, operator(tenant), "shop-flows", "1.3").libraries_removed == 0
    assert is_whole(database_url, tenant, library)


def test_a_library_a_publish_links_while_the_withdraw_waits_for_it_keeps_its_bytes(
    store: Store, tenant: Context, database_url: str
):
    """A publish finishing holds the library and links it; the withdraw waiting on it must see that link."""
    withdrawn_id = a_version(store, tenant, "1.3")
    library = a_library(store, tenant, withdrawn_id)
    finishing_id = a_version(store, tenant, "1.4")
    outcome: list[Removed] = []

    with psycopg.connect(database_url) as finishing:
        finishing.execute(
            "SELECT 1 FROM fcon.package_library WHERE tenant_id = %s AND sha256 = %s FOR SHARE",
            [tenant.tenant_id, library],
        )
        finishing.execute(
            "INSERT INTO fcon.published_version_library (tenant_id, version_id, library_sha256, created_at, created_by)"
            " VALUES (%s, %s, %s, now(), 'token:ci-publish')",
            [tenant.tenant_id, finishing_id, library],
        )
        thread = threading.Thread(target=lambda: outcome.append(withdraw(store, operator(tenant), "shop-flows", "1.3")))
        thread.start()
        time.sleep(0.5)  # the withdraw waits for the library's lock
        finishing.commit()
    thread.join(10)

    assert outcome[0].libraries_removed == 0
    assert is_whole(database_url, tenant, library)


def test_withdrawing_is_audited_with_its_reason(store: Store, tenant: Context, database_url: str):
    a_version(store, tenant)

    withdraw(store, operator(tenant), "shop-flows", "1.3")

    with psycopg.connect(database_url) as connection:
        found = connection.execute(
            "SELECT reason FROM fcon.audit WHERE tenant_id = %s AND table_name = 'fcon.published_version'"
            " AND action = 'update' AND after ->> 'state' = 'withdrawn'",
            [tenant.tenant_id],
        ).fetchall()
    assert found == [("a bad release",)]


def test_a_viewer_may_not_withdraw(store: Store, tenant: Context):
    a_version(store, tenant)

    with pytest.raises(NotAllowedError, match="withdraw package versions"):
        withdraw(store, Caller(tenant, Role.VIEWER), "shop-flows", "1.3")


# Uninstalling.


def test_an_uninstalled_version_keeps_its_file_and_can_be_installed_again(
    store: Store, tenant: Context, database_url: str
):
    version_id = installed(store, tenant)

    removed = uninstall(store, operator(tenant), "shop-flows", "1.3")

    assert not removed.file_removed
    assert row_of(database_url, version_id) == ("published", False, True)
    assert install(store, operator(tenant), InstallAsked("shop-flows", "1.3")).state == "installing"


def test_an_uninstalled_withdrawn_version_loses_its_files_bytes(store: Store, tenant: Context, database_url: str):
    version_id = installed(store, tenant)
    withdraw(store, operator(tenant), "shop-flows", "1.3")

    assert uninstall(store, operator(tenant), "shop-flows", "1.3").file_removed
    assert row_of(database_url, version_id) == ("withdrawn", False, False)


def test_a_version_not_installed_is_not_uninstalled(store: Store, tenant: Context):
    a_version(store, tenant)

    with pytest.raises(VersionActionRefusedError, match=r"shop-flows 1\.3 is not installed") as refused:
        uninstall(store, operator(tenant), "shop-flows", "1.3")

    assert refused.value.reason == "not-installed"


def test_unfinished_work_keeps_a_version_installed(store: Store, tenant: Context, database_url: str):
    version_id = installed(store, tenant)
    with psycopg.connect(database_url) as connection:
        found = connection.execute(
            "SELECT id FROM fcon.catalog_entry WHERE tenant_id = %s AND kind = 'flow'", [tenant.tenant_id]
        ).fetchone()
    assert found is not None
    with store.transaction(tenant) as tx:
        run_id = add_run(tx, NewRun(flow_id=found[0], started_by="hand", start_key="1"))
        add_task(tx, NewTask(kind="plan", flow_id=found[0], package_version="1.3", run_id=run_id))

    with pytest.raises(VersionActionRefusedError, match=r"unfinished work uses shop-flows 1\.3: 1 tasks not ended"):
        uninstall(store, operator(tenant), "shop-flows", "1.3")

    assert row_of(database_url, version_id) == ("installed", True, True)


def test_a_viewer_may_not_uninstall(store: Store, tenant: Context):
    installed(store, tenant)

    with pytest.raises(NotAllowedError, match="uninstall package versions"):
        uninstall(store, Caller(tenant, Role.VIEWER), "shop-flows", "1.3")


def test_a_refused_uninstall_is_audited(store: Store, tenant: Context, database_url: str):
    a_version(store, tenant)

    with pytest.raises(VersionActionRefusedError):
        uninstall(store, operator(tenant), "shop-flows", "1.3")

    with psycopg.connect(database_url) as connection:
        found = connection.execute(
            "SELECT row_key, reason FROM fcon.audit WHERE tenant_id = %s AND action = 'refused'", [tenant.tenant_id]
        ).fetchall()
    assert found == [("shop-flows/1.3", "uninstall refused: shop-flows 1.3 is not installed")]


@pytest.mark.parametrize("state", [None, "incomplete"], ids=["never-published", "publish-under-way"])
def test_a_version_not_published_here_is_not_withdrawn(store: Store, tenant: Context, state: str | None):
    if state is not None:
        a_version(store, tenant, state=state)

    with pytest.raises(VersionActionRefusedError, match="shop-flows 1.3 is not published here"):
        withdraw(store, operator(tenant), "shop-flows", "1.3")


def test_a_version_whose_file_is_emptied_already_is_withdrawn_all_the_same(store: Store, tenant: Context):
    """Two versions can be one file: the first one's withdrawal emptied it."""
    a_version(store, tenant)
    with store.transaction(tenant) as tx:
        assert empty_file(tx, sha256_of("shop-flows 1.3"))

    removed = withdraw(store, operator(tenant), "shop-flows", "1.3")

    assert (removed.already, removed.file_removed) == (False, False)
