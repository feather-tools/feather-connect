"""Installing a published version (package-install, design decisions 2, 3, 5 and 6; spec: package-install).

`install` marks the version installing and queues one request for any worker, or says it is
installed already; without a version it chooses the newest not withdrawn, trial versions only
when asked for. `finish_install` checks a worker's answer in the server and records the catalog,
or refuses the version naming the check. The registry's rows are written through the store as
a publish leaves them (`install_kit`).
"""

import json
from dataclasses import replace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from install_kit import a_version, answer_of, answered, requests_of, sha256_of

from fcon_server.catalog.definitions import read_definitions
from fcon_server.catalog.recording import record
from fcon_server.registry.install_refusals import VersionActionRefusedError
from fcon_server.registry.installing import (
    InstallAsked,
    InstallShown,
    Refusal,
    Waiting,
    finish_install,
    install,
    wait_for_install,
)
from fcon_server.store.context import Context
from fcon_server.store.tables import CATALOG_ENTRY, PACKAGE_VERSION
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, NotAllowedError, Role
from fcon_server.worker.heartbeats import start_worker

pytestmark = pytest.mark.database


def operator(context: Context) -> Caller:
    return Caller(replace(context, actor="user:7"), Role.OPERATOR)


def version_state(database_url: str, version_id: UUID) -> tuple[object, ...]:
    with psycopg.connect(database_url) as connection:
        found = connection.execute(
            "SELECT state, installed_at IS NOT NULL, refused_because FROM fcon.published_version WHERE id = %s",
            [version_id],
        ).fetchone()
    assert found is not None
    return found


def flows_in_catalog(database_url: str, context: Context) -> list[tuple[object, ...]]:
    with psycopg.connect(database_url) as connection:
        return connection.execute(
            "SELECT e.name, v.version, coalesce(s.value, 'off') FROM fcon.catalog_entry e"
            " JOIN fcon.package_version v ON v.tenant_id = e.tenant_id AND v.id = e.package_version_id"
            " LEFT JOIN fcon.operator_setting s ON s.tenant_id = e.tenant_id AND s.entry_id = e.id AND s.setting = 'on'"
            " WHERE e.tenant_id = %s AND e.kind = 'flow'",
            [context.tenant_id],
        ).fetchall()


def record_definitions_of(store: Store, context: Context, answer: bytes) -> None:
    """The package version recorded in the catalog, its entries moved to it, as `fcon catalog record` does."""
    record(store, Caller(context, Role.DEVELOPER), read_definitions(json.loads(answer)))


def in_code(database_url: str, context: Context) -> list[tuple[object, ...]]:
    with psycopg.connect(database_url) as connection:
        return connection.execute(
            "SELECT e.name, v.version, e.is_in_code FROM fcon.catalog_entry e"
            " JOIN fcon.package_version v ON v.tenant_id = e.tenant_id AND v.id = e.package_version_id"
            " WHERE e.tenant_id = %s ORDER BY e.name",
            [context.tenant_id],
        ).fetchall()


def kept_versions(database_url: str, context: Context) -> list[object]:
    with psycopg.connect(database_url) as connection:
        rows = connection.execute(
            "SELECT version FROM fcon.package_version WHERE tenant_id = %s ORDER BY version", [context.tenant_id]
        ).fetchall()
    return [row[0] for row in rows]


def refusals(database_url: str, context: Context) -> list[tuple[object, ...]]:
    with psycopg.connect(database_url) as connection:
        return connection.execute(
            "SELECT row_key, reason FROM fcon.audit WHERE tenant_id = %s AND action = 'refused'", [context.tenant_id]
        ).fetchall()


# Asking for an install.


def test_a_published_version_is_queued_for_a_worker(store: Store, tenant: Context, database_url: str):
    version_id = a_version(store, tenant)

    shown = install(store, operator(tenant), InstallAsked("shop-flows", "1.3"))

    assert shown == InstallShown(
        "shop-flows", "1.3", sha256_of("shop-flows 1.3"), "system:test", "installing", waiting_for_worker=True
    )
    assert version_state(database_url, version_id) == ("installing", False, None)
    assert [(each.state, each.tries) for each in requests_of(store, tenant, version_id)] == [("queued", 0)]


def test_asking_again_while_it_installs_queues_nothing_more(store: Store, tenant: Context):
    version_id = a_version(store, tenant)
    install(store, operator(tenant), InstallAsked("shop-flows", "1.3"))

    install(store, operator(tenant), InstallAsked("shop-flows", "1.3"))

    assert len(requests_of(store, tenant, version_id)) == 1


def test_with_a_live_worker_the_install_is_not_said_to_wait_for_one(store: Store, tenant: Context):
    a_version(store, tenant)
    start_worker(store, tenant, "1.0", ())

    assert not install(store, operator(tenant), InstallAsked("shop-flows", "1.3")).waiting_for_worker


def test_an_installed_version_is_said_to_be_installed_already(store: Store, tenant: Context):
    version_id = a_version(store, tenant)
    install(store, operator(tenant), InstallAsked("shop-flows", "1.3"))
    finish_install(store, tenant, answered(store, tenant, version_id, answer=answer_of()))

    shown = install(store, operator(tenant), InstallAsked("shop-flows", "1.3"))

    assert (shown.state, shown.already) == ("installed", True)


def test_a_version_not_published_here_is_refused_and_audited(store: Store, tenant: Context, database_url: str):
    a_version(store, tenant, "1.4", state="incomplete")

    with pytest.raises(VersionActionRefusedError, match=r"shop-flows 1\.4 is not published here") as refused:
        install(store, operator(tenant), InstallAsked("shop-flows", "1.4"))

    assert refused.value.reason == "not-found"
    assert refusals(database_url, tenant) == [
        ("shop-flows/1.4", "install refused: shop-flows 1.4 is not published here")
    ]


def test_a_withdrawn_version_is_refused(store: Store, tenant: Context):
    a_version(store, tenant, state="withdrawn")

    with pytest.raises(VersionActionRefusedError, match=r"shop-flows 1\.3 is withdrawn") as refused:
        install(store, operator(tenant), InstallAsked("shop-flows", "1.3"))

    assert refused.value.fix == "Publish a new version with the fix, then install that."


def test_a_viewer_may_not_install(store: Store, tenant: Context):
    a_version(store, tenant)

    with pytest.raises(NotAllowedError, match="install package versions"):
        install(store, Caller(tenant, Role.VIEWER), InstallAsked("shop-flows", "1.3"))


# Without a version.


def test_without_a_version_the_newest_not_withdrawn_is_chosen(store: Store, tenant: Context):
    for version, state in (("1.2", "published"), ("1.10", "published"), ("1.11", "withdrawn"), ("1.9", "refused")):
        a_version(store, tenant, version, state=state)

    shown = install(store, operator(tenant), InstallAsked("shop-flows"))

    assert (shown.version, shown.chosen, shown.checksum) == ("1.10", True, sha256_of("shop-flows 1.10"))


def test_a_trial_version_is_chosen_only_when_asked_for(store: Store, tenant: Context):
    a_version(store, tenant, "1.3")
    a_version(store, tenant, "1.4rc1")

    assert install(store, operator(tenant), InstallAsked("shop-flows")).version == "1.3"
    assert install(store, operator(tenant), InstallAsked("shop-flows", trial=True)).version == "1.4rc1"


def test_a_package_with_only_trial_versions_says_how_to_choose_one(store: Store, tenant: Context):
    a_version(store, tenant, "1.4rc1")

    with pytest.raises(VersionActionRefusedError, match="has only trial versions published") as refused:
        install(store, operator(tenant), InstallAsked("shop-flows"))

    assert refused.value.fix == "Name the version, or ask for trial versions: fcon install shop-flows --trial."


def test_a_package_with_nothing_published_is_refused(store: Store, tenant: Context):
    with pytest.raises(VersionActionRefusedError, match="shop-flows is not published here"):
        install(store, operator(tenant), InstallAsked("shop-flows"))


# Finishing an answered install.


def test_an_answer_is_recorded_in_the_catalog_its_flow_off(store: Store, tenant: Context, database_url: str):
    version_id = a_version(store, tenant)
    install(store, operator(tenant), InstallAsked("shop-flows", "1.3"))
    request_id = answered(store, tenant, version_id, answer=answer_of())

    assert finish_install(store, tenant, request_id)

    assert version_state(database_url, version_id) == ("installed", True, None)
    assert flows_in_catalog(database_url, tenant) == [("shop-flows.orders-sync", "1.3", "off")]
    assert [each.state for each in requests_of(store, tenant, version_id)] == ["done"]


def test_an_install_keeps_the_versions_definitions_and_leaves_the_catalog_on_the_switched_on_one(
    store: Store, tenant: Context, database_url: str
):
    record_definitions_of(store, tenant, answer_of(version="1.2"))
    version_id = a_version(store, tenant)
    install(store, operator(tenant), InstallAsked("shop-flows", "1.3"))
    request_id = answered(store, tenant, version_id, answer=answer_of(flow="stock-sync"))

    assert finish_install(store, tenant, request_id)

    assert version_state(database_url, version_id) == ("installed", True, None)
    assert in_code(database_url, tenant) == [
        ("shop-flows.orders-sync", "1.2", True),
        ("shop-flows.stock-sync", "1.3", False),
    ]
    assert kept_versions(database_url, tenant) == ["1.2", "1.3"]


def test_an_answer_is_finished_once(store: Store, tenant: Context):
    version_id = a_version(store, tenant)
    install(store, operator(tenant), InstallAsked("shop-flows", "1.3"))
    request_id = answered(store, tenant, version_id, answer=answer_of())
    finish_install(store, tenant, request_id)

    assert not finish_install(store, tenant, request_id)


def test_a_workers_refusal_refuses_the_version(store: Store, tenant: Context, database_url: str):
    version_id = a_version(store, tenant)
    install(store, operator(tenant), InstallAsked("shop-flows", "1.3"))
    refusal = {"refused_check": "load", "refused_problem": "it crashed", "refused_fix": "Fix it."}
    finish_install(store, tenant, answered(store, tenant, version_id, **refusal))

    shown = install(store, operator(tenant), InstallAsked("shop-flows", "1.3"))

    assert version_state(database_url, version_id)[0] == "installing"  # asked again: queued again
    assert [each.state for each in requests_of(store, tenant, version_id)] == ["queued", "done"]
    assert shown.state == "installing"


def test_a_refused_version_shows_its_refusal(store: Store, tenant: Context, database_url: str):
    version_id = a_version(store, tenant)
    asked = install(store, operator(tenant), InstallAsked("shop-flows", "1.3"))
    finish_install(store, tenant, answered(store, tenant, version_id, answer=b"not json"))

    shown = wait_for_install(
        store, operator(tenant), replace(asked, waiting_for_worker=False), Waiting(sleep=lambda _: None)
    )

    assert shown.state == "refused"
    assert shown.refusal == Refusal(
        "load",
        "its answer is not JSON (Expecting value at line 1)",
        "Fix the package's code so fcon build passes, then publish a new version.",
    )
    assert version_state(database_url, version_id) == (
        "refused",
        False,
        "load: its answer is not JSON (Expecting value at line 1)",
    )


def test_an_answer_whose_reading_fails_unexpectedly_refuses_the_version(
    store: Store, tenant: Context, database_url: str, monkeypatch: pytest.MonkeyPatch
):
    def failing(_raw: bytes, _package: str, _version: str) -> None:
        raise ValueError("a reading the server never expected to fail")

    monkeypatch.setattr("fcon_server.registry.installing.read_answer", failing)
    version_id = a_version(store, tenant)
    install(store, operator(tenant), InstallAsked("shop-flows", "1.3"))

    assert finish_install(store, tenant, answered(store, tenant, version_id, answer=answer_of()))

    assert version_state(database_url, version_id) == ("refused", False, "load: its answer could not be read")
    assert [each.state for each in requests_of(store, tenant, version_id)] == ["done"]


def test_a_name_the_catalog_holds_for_another_package_is_refused(store: Store, tenant: Context, database_url: str):
    with store.transaction(tenant) as tx:
        other = tx.insert(PACKAGE_VERSION, {"package": "other", "version": "1.0", "checksum": "0" * 64})
        values = {"kind": "flow", "name": "shop-flows.orders-sync", "package": "other"}
        tx.insert(CATALOG_ENTRY, values | {"package_version_id": other["id"], "is_in_code": True})
    version_id = a_version(store, tenant)
    install(store, operator(tenant), InstallAsked("shop-flows", "1.3"))

    finish_install(store, tenant, answered(store, tenant, version_id, answer=answer_of()))

    shown = install(store, operator(tenant), InstallAsked("shop-flows", "1.3"))
    assert shown.state == "installing"  # a refused version may be asked again
    with psycopg.connect(database_url) as connection:
        found = connection.execute(
            "SELECT refused_problem FROM fcon.install_request WHERE version_id = %s AND state = 'done'", [version_id]
        ).fetchall()
    assert found == [("the name shop-flows.orders-sync belongs to another package",)]


def pushed_by_webhook(package: str, version: str) -> bytes:
    """A load check's answer: one dataset of `package`, pushed by a webhook signed with shop-orders' shop_webhook."""
    dataset: dict[str, Any] = {
        "name": f"{package}.orders",
        "key": ["order_id"],
        "source": {"class": "shop.Orders", "described": {}, "settings_schema": None, "connection": "shop-orders"},
        "change": {"kind": "events", "secret": "shop_webhook", "signature": "hmac-sha256"},
    }
    return json.dumps({"package": package, "version": version, "flows": [], "datasets": [dataset]}).encode()


def test_a_webhook_secret_another_packages_dataset_in_the_code_has_is_refused(
    store: Store, tenant: Context, database_url: str
):
    record_definitions_of(store, tenant, pushed_by_webhook("refund-flows", "1.0"))
    version_id = a_version(store, tenant)
    install(store, operator(tenant), InstallAsked("shop-flows", "1.3"))

    assert finish_install(
        store, tenant, answered(store, tenant, version_id, answer=pushed_by_webhook("shop-flows", "1.3"))
    )

    state, installed_at, because = version_state(database_url, version_id)
    assert (state, installed_at) == ("refused", False)
    assert str(because).startswith("load: the catalog can't record it: shop-flows.orders's webhook secret shop_webhook")
    assert kept_versions(database_url, tenant) == ["1.0"]


def signing_in_wrongly(package: str, version: str) -> bytes:
    """A load check's answer: one dataset of `package` whose connector's sign-in is spelled wrong."""
    dataset: dict[str, Any] = {
        "name": f"{package}.invoices",
        "key": ["id"],
        "source": {
            "class": "pos.Invoices",
            "described": {},
            "settings_schema": None,
            "connection": "shop-pos",
            "sign_in": {"grant": "refresh_token"},
        },
    }
    return json.dumps({"package": package, "version": version, "flows": [], "datasets": [dataset]}).encode()


def test_a_sign_in_the_catalog_refuses_refuses_the_version_rather_than_leaving_it_installing(
    store: Store, tenant: Context, database_url: str
):
    version_id = a_version(store, tenant)
    install(store, operator(tenant), InstallAsked("shop-flows", "1.3"))

    assert finish_install(
        store, tenant, answered(store, tenant, version_id, answer=signing_in_wrongly("shop-flows", "1.3"))
    )

    state, installed_at, because = version_state(database_url, version_id)
    assert (state, installed_at) == ("refused", False)
    assert str(because).startswith("load: the catalog can't record it: shop-flows.invoices:")


# Waiting for it.


def test_with_no_worker_the_wait_ends_at_once(store: Store, tenant: Context):
    a_version(store, tenant)
    shown = install(store, operator(tenant), InstallAsked("shop-flows", "1.3"))
    slept: list[float] = []

    waited = wait_for_install(store, operator(tenant), shown, Waiting(sleep=slept.append))

    assert (waited, slept) == (shown, [])


def test_the_wait_finishes_an_answered_install(store: Store, tenant: Context):
    version_id = a_version(store, tenant)
    start_worker(store, tenant, "1.0", ())
    shown = install(store, operator(tenant), InstallAsked("shop-flows", "1.3"))
    answered(store, tenant, version_id, answer=answer_of())

    waited = wait_for_install(store, operator(tenant), shown, Waiting(sleep=lambda _: None))

    assert waited.state == "installed"


def test_the_wait_gives_up_after_its_time(store: Store, tenant: Context):
    a_version(store, tenant)
    start_worker(store, tenant, "1.0", ())
    shown = install(store, operator(tenant), InstallAsked("shop-flows", "1.3"))
    times = iter([0.0, 1.0, 2.0, 99.0])

    waited = wait_for_install(
        store, operator(tenant), shown, Waiting(wait_s=5, sleep=lambda _: None, clock=lambda: next(times))
    )

    assert waited.state == "installing"


def test_a_refused_version_asked_again_meanwhile_is_shown_without_the_old_refusal(
    store: Store, tenant: Context, database_url: str
):
    """The version still reads as refused, and its latest request, queued since, has no refusal to show."""
    version_id = a_version(store, tenant)
    start_worker(store, tenant, "1.0", ())
    asked = install(store, operator(tenant), InstallAsked("shop-flows", "1.3"))

    def refused_meanwhile(_seconds: float) -> None:
        with psycopg.connect(database_url) as connection:
            connection.execute("UPDATE fcon.published_version SET state = 'refused' WHERE id = %s", [version_id])

    shown = wait_for_install(store, operator(tenant), asked, Waiting(sleep=refused_meanwhile))

    assert (shown.state, shown.refusal) == ("refused", None)


def test_a_version_withdrawn_while_its_install_ends_stays_withdrawn(store: Store, tenant: Context, database_url: str):
    version_id = a_version(store, tenant)
    install(store, operator(tenant), InstallAsked("shop-flows", "1.3"))
    request_id = answered(store, tenant, version_id, answer=answer_of())
    with psycopg.connect(database_url) as connection:
        connection.execute("UPDATE fcon.published_version SET state = 'withdrawn' WHERE id = %s", [version_id])

    assert finish_install(store, tenant, request_id)

    assert version_state(database_url, version_id)[0] == "withdrawn"
