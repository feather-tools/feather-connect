"""A package's versions as its page lists them (packages-flows-workers-pages; `registry.package_versions`).

Newest published first, a page at a time, each with its state, who published it, whether it is on,
and a refused one's problem and fix; for an operator or above, a package of another tenant not found.
"""

from collections.abc import Callable
from dataclasses import replace

import pytest
from install_kit import a_version, answered
from switch_kit import installed, operator, state_of, switched_on

from fcon_server.registry import package_versions
from fcon_server.registry.installing import InstallAsked, finish_install, install
from fcon_server.registry.package_versions import PackagePage, package_page
from fcon_server.registry.removing import withdraw
from fcon_server.registry.switching import switch
from fcon_server.store.context import Context
from fcon_server.store.errors import NotFoundError
from fcon_server.store.transaction import Store
from fcon_server.users.accounts import NewUser, add_user
from fcon_server.users.rights import Caller, NotAllowedError, Role

pytestmark = pytest.mark.database


def shown(store: Store, context: Context) -> PackagePage:
    return package_page(store, operator(context), "shop-flows")


def test_the_versions_are_listed_newest_first_with_their_state(store: Store, tenant: Context):
    installed(store, tenant, "1.2")
    switched_on(store, tenant, "1.2")
    a_version(store, tenant, "1.3")
    a_version(store, tenant, "1.4", state="incomplete")

    page = shown(store, tenant)

    assert [(each.version, each.state, each.is_installed, each.is_on) for each in page.versions] == [
        ("1.3", "published", False, False),
        ("1.2", "installed", True, True),
    ]
    assert (page.package.live, page.read_version, page.older, page.installing) == (
        "1.2",
        state_of(store, tenant).row_version,
        None,
        (),
    )


def test_a_withdrawn_version_switched_on_still_shows_as_installed(store: Store, tenant: Context):
    installed(store, tenant, "1.3")
    switched_on(store, tenant, "1.3")
    withdraw(store, operator(tenant), "shop-flows", "1.3")

    [version] = shown(store, tenant).versions

    assert (version.state, version.is_installed, version.is_on) == ("withdrawn", True, True)


def test_a_refused_version_says_why_and_what_to_do(store: Store, tenant: Context):
    version_id = a_version(store, tenant, "1.3")
    install(store, operator(tenant), InstallAsked("shop-flows", "1.3"))
    refused = {"refused_check": "load", "refused_problem": "no module named shop_tools", "refused_fix": "Fix the code."}
    assert finish_install(store, tenant, answered(store, tenant, version_id, **refused))

    [version] = shown(store, tenant).versions

    assert (version.state, version.refused_check, version.refused_problem, version.refused_fix) == (
        "refused",
        "load",
        "no module named shop_tools",
        "Fix the code.",
    )


def test_a_version_being_installed_is_named(store: Store, tenant: Context):
    a_version(store, tenant, "1.3")
    install(store, operator(tenant), InstallAsked("shop-flows", "1.3"))

    page = shown(store, tenant)

    assert (page.installing, page.is_without_worker) == (("1.3",), True)


def test_a_package_never_switched_is_read_at_version_0(store: Store, tenant: Context):
    installed(store, tenant, "1.3")
    page = shown(store, tenant)

    switch(store, operator(tenant), "shop-flows", "1.3", read_version=page.read_version)

    assert (page.read_version, shown(store, tenant).package.waiting_for_worker) == (0, True)


def test_who_published_shows_by_name(store: Store, tenant: Context):
    olive = add_user(store, Caller(tenant, Role.ADMINISTRATOR), NewUser("olive", "blue-harbour-lamp", Role.OPERATOR))
    a_version(store, replace(tenant, actor=f"user:{olive.id}"), "1.3")
    a_version(store, tenant, "1.4")

    assert [each.published_by for each in shown(store, tenant).versions] == ["system:test", "olive"]


def test_older_versions_are_on_the_next_page(store: Store, tenant: Context, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(package_versions, "PAGE", 2)
    for version in ("1.1", "1.2", "1.3"):
        a_version(store, tenant, version)

    newest = shown(store, tenant)
    older = package_page(store, operator(tenant), "shop-flows", newest.older)

    assert [each.version for each in newest.versions] == ["1.3", "1.2"]
    assert ([each.version for each in older.versions], older.older) == (["1.1"], None)


def test_another_tenant_s_package_is_not_found(store: Store, tenant: Context, new_tenant: Callable[[], Context]):
    a_version(store, tenant, "1.3")

    with pytest.raises(NotFoundError):
        shown(store, new_tenant())


def test_a_viewer_may_not_see_the_versions(store: Store, tenant: Context):
    a_version(store, tenant, "1.3")

    with pytest.raises(NotAllowedError):
        package_page(store, Caller(tenant, Role.VIEWER), "shop-flows")
