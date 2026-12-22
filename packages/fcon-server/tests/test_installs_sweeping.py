"""The sweeper finishing installs a worker answered and no one waited for (package-install, design decision 3).

An install's route waits a bounded time; past it, the scheduler's leader finishes the answer in
its sweep, in the request's tenant, as the route would have.
"""

from collections.abc import Callable
from dataclasses import replace

import psycopg
import pytest
from install_kit import a_version, answer_of, answered, requests_of

from fcon_server.engine.sweeper import finish_answered_installs
from fcon_server.registry.installing import InstallAsked, install
from fcon_server.store.context import Context
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller, Role

pytestmark = pytest.mark.database


@pytest.fixture
def sweeper(new_tenant: Callable[[], Context]) -> Context:
    return new_tenant()


def test_an_answered_install_is_finished_by_the_sweep(
    store: Store, tenant: Context, sweeper: Context, database_url: str
):
    version_id = a_version(store, tenant)
    install(store, Caller(replace(tenant, actor="user:7"), Role.OPERATOR), InstallAsked("shop-flows", "1.3"))
    answered(store, tenant, version_id, answer=answer_of())

    finish_answered_installs(store, sweeper)

    assert [each.state for each in requests_of(store, tenant, version_id)] == ["done"]
    with psycopg.connect(database_url) as connection:
        found = connection.execute("SELECT state FROM fcon.published_version WHERE id = %s", [version_id]).fetchone()
    assert found == ("installed",)
